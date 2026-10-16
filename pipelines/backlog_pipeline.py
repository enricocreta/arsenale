"""
Terminal v0 - backlog module.

Rebuilds the public-contract backlog of a list of Italian companies from ANAC
open data (dati.anticorruzione.it) and computes, per company:

  - backlog_eur          value still to be delivered on awarded public contracts
  - committed_12m_eur    part of that backlog expected to be delivered in the next 12 months
  - backlog_cover_years  backlog / annual revenue      (needs revenue in companies.csv)
  - committed_12m_ratio  committed_12m / annual revenue (proxy for saturation)
  - defense share of backlog (needs CIG master data, see --cig-years)

Everything is matched on the tax code (codice fiscale / partita IVA), never on names.

Usage
  python backlog_pipeline.py --companies companies.csv --mode increments --since 2026-10
  python backlog_pipeline.py --companies companies.csv --mode full --cig-years 2023 2024 2025
"""
from __future__ import annotations

import argparse
import logging
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import requests

BASE = "https://dati.anticorruzione.it/opendata"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")  # the portal's firewall rejects default clients
CHUNK = 200_000

# Roles that execute the contract. Auxiliary firms, designers and qualifying
# subcontractors lend requirements but do not deliver the work.
EXCLUDED_ROLES = {"IMPRESA AUSILIARIA", "PROGETTISTA INCARICATO", "SUBAPPALTATORE QUALIFICANTE IN OFFERTA"}

# Default contract length when no date or planned duration is available (days).
DEFAULT_DAYS = {"FORNITURE": 365, "SERVIZI": 730, "LAVORI": 540}
FALLBACK_DAYS = 365

# CPV families that are military by definition (Directive 2009/81 scope).
DEFENSE_CPV_PREFIXES = ("353", "354", "355", "356", "357", "358",  # weapons, vehicles, ships, aircraft, electronics, support equipment
                        "5063", "5064", "5065", "5066")            # repair of military vehicles, ships, aircraft, electronics
DEFENSE_BUYER_KEYWORDS = ("MINISTERO DELLA DIFESA", "MINISTERO DIFESA", "MIN DIFESA", "STATO MAGGIORE",
                          "SEGRETARIATO GENERALE DELLA DIFESA", "DIREZIONE ARMAMENTI", "AGENZIA INDUSTRIE DIFESA",
                          "ESERCITO", "MARINA MILITARE", "AERONAUTICA MILITARE", "GENIO MILITARE", "BRIGATA",
                          "REGGIMENTO", "ARSENALE", "COMANDO LOGISTICO", "POLO DI MANTENIMENTO", "FORZE SPECIALI")
NOT_DEFENSE_BUYER = ("DIFESA CIVILE", "VIGILI DEL FUOCO")
SECURITY_BUYER_KEYWORDS = ("CARABINIERI", "GUARDIA DI FINANZA", "POLIZIA", "VIGILI DEL FUOCO", "PENITENZIARIA")

log = logging.getLogger("backlog")


# --------------------------------------------------------------------------- download

def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json, */*"})
    return s


def list_csv_resources(sess: requests.Session, dataset: str) -> list[dict]:
    r = sess.get(f"{BASE}/api/3/action/package_show", params={"id": dataset}, timeout=60)
    r.raise_for_status()
    return [x for x in r.json()["result"]["resources"]
            if x.get("format") == "CSV" and str(x.get("url", "")).endswith(".zip")]


def pick_resources(resources: list[dict], dataset: str, mode: str, since: str | None) -> list[dict]:
    """full = the full dump + every monthly increment; increments = monthly files from `since` (YYYY-MM) on."""
    full = [x for x in resources if x["name"] == f"{dataset}_csv"]
    incr = sorted((x for x in resources if x["name"][:8].isdigit()), key=lambda x: x["name"])
    if since:
        key = since.replace("-", "") + "01"
        incr = [x for x in incr if x["name"][:8] >= key]
    return (full + incr) if mode == "full" else incr


def download(sess: requests.Session, url: str, dest: Path, retries: int = 3) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        log.info("cached  %s", dest.name)
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    for attempt in range(1, retries + 1):
        try:
            log.info("fetch   %s", url)
            with sess.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for block in r.iter_content(1 << 20):
                        f.write(block)
            tmp.rename(dest)
            return dest
        except requests.RequestException as e:
            log.warning("attempt %d failed: %s", attempt, e)
            time.sleep(5 * attempt)
    raise RuntimeError(f"could not download {url}")


def fetch_dataset(sess, dataset: str, mode: str, since: str | None, raw: Path) -> list[Path]:
    picked = pick_resources(list_csv_resources(sess, dataset), dataset, mode, since)
    if not picked:
        raise RuntimeError(f"no CSV resources selected for {dataset} (mode={mode}, since={since})")
    return [download(sess, x["url"], raw / dataset / Path(x["url"]).name) for x in picked]


def fetch_cig_master(sess, years: list[int], with_increments: bool, raw: Path) -> list[Path]:
    paths = []
    for y in years:
        for x in sorted(list_csv_resources(sess, f"cig-{y}"), key=lambda r: r["name"]):
            paths.append(download(sess, x["url"], raw / f"cig-{y}" / Path(x["url"]).name))
    if with_increments:
        for x in sorted(list_csv_resources(sess, "cig"), key=lambda r: r["name"]):
            paths.append(download(sess, x["url"], raw / "cig" / Path(x["url"]).name))
    return paths


# --------------------------------------------------------------------------- streaming filter

def stream_filter(zips: list[Path], key: str, values: set[str], usecols: list[str] | None = None,
                  dedupe: bool = False, truncate: dict[str, int] | None = None) -> pd.DataFrame:
    """Read every CSV inside the zips in chunks and keep rows whose `key` is in `values`.
    Files are processed in order, so later monthly increments come last (dedupe with keep='last').

    dedupe=True keeps only the last row per key as it goes, so master data repeated across yearly
    files and monthly increments never piles up in memory; truncate caps long text columns."""
    out = []

    def compact() -> None:
        if dedupe and len(out) > 1:
            merged = pd.concat(out, ignore_index=True).drop_duplicates(key.lower(), keep="last")
            out.clear()
            out.append(merged)

    for zp in zips:
        with zipfile.ZipFile(zp) as z:
            for member in (m for m in z.namelist() if m.lower().endswith(".csv")):
                with z.open(member) as fh:
                    reader = pd.read_csv(fh, sep=";", dtype=str, chunksize=CHUNK, usecols=usecols,
                                         on_bad_lines="skip", encoding="utf-8", encoding_errors="replace")
                    for chunk in reader:
                        chunk.columns = [c.lower() for c in chunk.columns]
                        hit = chunk[chunk[key.lower()].isin(values)]
                        if len(hit):
                            hit = hit.copy()
                            for col, n in (truncate or {}).items():
                                if col in hit:
                                    hit[col] = hit[col].str.slice(0, n)
                            out.append(hit)
                            if len(out) >= 20:
                                compact()
    if not out:
        return pd.DataFrame()
    compact()
    return pd.concat(out, ignore_index=True)


def _cols(zp: Path, wanted: list[str]) -> list[str]:
    """Return the header names (original case) that match `wanted`, case-insensitively."""
    with zipfile.ZipFile(zp) as z:
        member = next(m for m in z.namelist() if m.lower().endswith(".csv"))
        header = pd.read_csv(z.open(member), sep=";", nrows=0).columns
    w = {c.lower() for c in wanted}
    return [c for c in header if c.lower() in w]


# --------------------------------------------------------------------------- backlog model

@dataclass
class Paths:
    winners: list[Path]
    awards: list[Path]
    starts: list[Path]
    ends: list[Path]
    progress: list[Path]
    cig: list[Path]


def load(p: Paths, tax_codes: set[str]) -> dict[str, pd.DataFrame]:
    log.info("filtering winners for %d tax codes", len(tax_codes))
    w = stream_filter(p.winners, "codice_fiscale", tax_codes)
    if w.empty:
        raise RuntimeError("none of the tax codes appears as a contract winner in the selected files")
    w = w[~w["ruolo"].isin(EXCLUDED_ROLES)].drop_duplicates(["cig", "codice_fiscale", "id_aggiudicazione"], keep="last")
    ids, cigs = set(w["id_aggiudicazione"]), set(w["cig"])

    log.info("counting consortium members on %d awards", len(ids))
    members = stream_filter(p.winners, "id_aggiudicazione", ids, usecols=_cols(p.winners[0], ["id_aggiudicazione", "codice_fiscale", "ruolo"]))
    members = members[~members["ruolo"].isin(EXCLUDED_ROLES)].drop_duplicates(["id_aggiudicazione", "codice_fiscale"])
    n_members = members.groupby("id_aggiudicazione")["codice_fiscale"].nunique().rename("n_members")

    log.info("filtering awards, starts, ends, progress on %d CIGs", len(cigs))
    a = stream_filter(p.awards, "cig", cigs, usecols=_cols(p.awards[0], [
        "cig", "id_aggiudicazione", "data_aggiudicazione_definitiva", "esito", "importo_aggiudicazione"]))
    s = stream_filter(p.starts, "cig", cigs, usecols=_cols(p.starts[0], [
        "cig", "data_stipula_contratto", "data_esecutivita_contratto", "data_termine_contrattuale",
        "data_verbale_consegna_definitiva", "data_inizio_effettiva"]))
    e = stream_filter(p.ends, "cig", cigs, usecols=_cols(p.ends[0], [
        "cig", "data_effettiva_ultimazione", "data_conclusione_anticipata"]))
    g = stream_filter(p.progress, "cig", cigs, usecols=_cols(p.progress[0], [
        "cig", "importo_sal", "progressivo_sal", "data_emissione_sal"]))
    c = pd.DataFrame()
    if p.cig:
        log.info("filtering CIG master data")
        c = stream_filter(p.cig, "cig", cigs, usecols=_cols(p.cig[0], [
            "cig", "oggetto_lotto", "oggetto_principale_contratto", "denominazione_amministrazione_appaltante",
            "cf_amministrazione_appaltante", "cod_cpv", "durata_prevista", "importo_lotto"]),
            dedupe=True, truncate={"oggetto_lotto": 160, "denominazione_amministrazione_appaltante": 100})
    return {"winners": w, "n_members": n_members, "awards": a, "starts": s, "ends": e, "progress": g, "cig": c}


def _date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce", format="%Y-%m-%d")


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def sal_progress(g: pd.DataFrame) -> pd.Series:
    """Amount certified so far per CIG. ANAC filers report SAL either as running totals or as
    per-period amounts; a non-decreasing series is read as cumulative (take the last), otherwise summed."""
    if g.empty:
        return pd.Series(dtype=float, name="sal_amount")
    g = g.assign(v=_num(g["importo_sal"]), k=_num(g["progressivo_sal"])).dropna(subset=["v"]).sort_values(["cig", "k"])

    def one(x: pd.DataFrame) -> float:  # x holds the SAL amounts of one CIG, in filing order
        v = x["v"].to_numpy()
        return float(v[-1]) if (len(v) > 1 and (v[1:] >= v[:-1]).all()) else float(v.sum())

    return g.groupby("cig")[["v"]].apply(one).rename("sal_amount")


def build(d: dict[str, pd.DataFrame], companies: pd.DataFrame, as_of: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
    w = d["winners"].merge(d["n_members"], left_on="id_aggiudicazione", right_index=True, how="left")
    w["n_members"] = w["n_members"].fillna(1).clip(lower=1)

    a = d["awards"].drop_duplicates(["cig", "id_aggiudicazione"], keep="last")
    a = a[a["esito"].fillna("AGGIUDICATA").str.upper().str.startswith("AGGIUDICAT")]
    # empty ids would match each other (a cross product) and an id filed twice would duplicate rows:
    # join on non-empty, unique ids only; the CIG fallback below covers the rest
    by_id = (a[["id_aggiudicazione", "importo_aggiudicazione", "data_aggiudicazione_definitiva"]]
             .dropna(subset=["id_aggiudicazione"]).drop_duplicates("id_aggiudicazione", keep="last"))
    x = w.merge(by_id, on="id_aggiudicazione", how="left")
    # some awards are filed under a different id: fall back to the CIG
    miss = x["importo_aggiudicazione"].isna()
    if miss.any():
        by_cig = a.drop_duplicates("cig", keep="last").set_index("cig")
        x.loc[miss, "importo_aggiudicazione"] = x.loc[miss, "cig"].map(by_cig["importo_aggiudicazione"])
        x.loc[miss, "data_aggiudicazione_definitiva"] = x.loc[miss, "cig"].map(by_cig["data_aggiudicazione_definitiva"])

    # one row per firm per tender: ANAC sometimes files the same award under two ids (re-filings,
    # corrections), which double-counted backlog. Keep the latest award record.
    x["_d"] = pd.to_datetime(x["data_aggiudicazione_definitiva"], errors="coerce")
    x = x.sort_values(["_d", "id_aggiudicazione"], na_position="first") \
         .drop_duplicates(["codice_fiscale", "cig"], keep="last").drop(columns="_d")

    x = x.merge(d["starts"].drop_duplicates("cig", keep="last"), on="cig", how="left")
    x = x.merge(d["ends"].drop_duplicates("cig", keep="last"), on="cig", how="left")
    x = x.merge(sal_progress(d["progress"]), left_on="cig", right_index=True, how="left")
    if not d["cig"].empty:
        x = x.merge(d["cig"].drop_duplicates("cig", keep="last"), on="cig", how="left")
    for col in ("oggetto_lotto", "oggetto_principale_contratto", "denominazione_amministrazione_appaltante",
                "cod_cpv", "descrizione_cpv", "durata_prevista"):
        if col not in x:
            x[col] = pd.NA

    amount = _num(x["importo_aggiudicazione"])
    x["share"] = 1 / x["n_members"]
    x["amount_share_eur"] = amount * x["share"]

    start = (_date(x["data_inizio_effettiva"]).fillna(_date(x["data_verbale_consegna_definitiva"]))
             .fillna(_date(x["data_stipula_contratto"])).fillna(_date(x["data_esecutivita_contratto"]))
             .fillna(_date(x["data_aggiudicazione_definitiva"])))
    end_contract = _date(x["data_termine_contrattuale"])
    planned_days = _num(x["durata_prevista"])
    default_days = x["oggetto_principale_contratto"].map(DEFAULT_DAYS).fillna(FALLBACK_DAYS)

    has_end = end_contract.notna() & (end_contract > start)
    has_plan = ~has_end & planned_days.gt(0)
    end = end_contract.where(has_end)
    end = end.fillna(start + pd.to_timedelta(planned_days.where(has_plan), unit="D"))
    end = end.fillna(start + pd.to_timedelta(default_days, unit="D"))
    x["start"], x["end"] = start, end
    x["date_source"] = pd.Series("default", index=x.index).mask(has_plan, "planned_duration").mask(has_end, "contract_dates")

    finished = _date(x["data_effettiva_ultimazione"]).fillna(_date(x["data_conclusione_anticipata"]))
    x["completed"] = finished.notna() & (finished <= as_of)

    span = (end - start).dt.days.clip(lower=1)
    time_prog = ((as_of - start).dt.days / span).clip(0, 1)
    sal_prog = (x["sal_amount"] / amount).clip(0, 1)
    x["progress_source"] = "time_elapsed"
    x.loc[sal_prog.notna(), "progress_source"] = "sal_payments"
    x["progress"] = sal_prog.fillna(time_prog)
    x.loc[x["completed"], "progress"] = 1.0
    x.loc[start.isna(), "progress"] = pd.NA  # no usable date at all

    x["backlog_eur"] = (x["amount_share_eur"] * (1 - x["progress"])).clip(lower=0)
    days_left = (end - as_of).dt.days
    x["committed_12m_eur"] = (x["backlog_eur"] * (365 / days_left.where(days_left > 365, 365))).clip(upper=x["backlog_eur"])
    x.loc[days_left <= 0, "committed_12m_eur"] = x["backlog_eur"]

    cpv = x["cod_cpv"].fillna("").str.replace("-", "", regex=False)
    buyer = x["denominazione_amministrazione_appaltante"].fillna("").str.upper()
    defense_cpv = cpv.str.startswith(DEFENSE_CPV_PREFIXES)
    defense_buyer = buyer.str.contains("|".join(DEFENSE_BUYER_KEYWORDS), regex=True) & ~buyer.str.contains("|".join(NOT_DEFENSE_BUYER), regex=True)
    security_buyer = buyer.str.contains("|".join(SECURITY_BUYER_KEYWORDS), regex=True)
    x["defense"] = pd.Series("unknown", index=x.index)
    known = x["cod_cpv"].notna() | x["denominazione_amministrazione_appaltante"].notna()
    x.loc[known, "defense"] = "no"
    x.loc[known & security_buyer, "defense"] = "security_buyer"
    x.loc[known & defense_buyer, "defense"] = "defense_buyer"
    x.loc[known & defense_cpv, "defense"] = "defense_cpv"

    # Confidence: actual contract dates or SAL payments = high; planned duration = medium;
    # default duration = low. Splitting a consortium award equally lowers it one notch.
    rank = pd.Series(1, index=x.index).mask(x["date_source"] == "planned_duration", 2).mask(
        (x["date_source"] == "contract_dates") | (x["progress_source"] == "sal_payments"), 3)
    rank = rank - (x["n_members"] > 1).astype(int)
    x["confidence"] = rank.clip(1, 3).map({1: "low", 2: "medium", 3: "high"})
    x.loc[x["completed"], "confidence"] = "high"
    x.loc[amount.isna() | start.isna(), "confidence"] = "unusable"

    contracts = x[[
        "codice_fiscale", "denominazione", "cig", "ruolo", "n_members", "share", "oggetto_lotto",
        "denominazione_amministrazione_appaltante", "cod_cpv", "descrizione_cpv", "defense",
        "importo_aggiudicazione", "amount_share_eur", "start", "end", "date_source", "progress",
        "progress_source", "completed", "backlog_eur", "committed_12m_eur", "confidence",
    ]].sort_values(["codice_fiscale", "backlog_eur"], ascending=[True, False])

    u = contracts[contracts["confidence"] != "unusable"]
    agg = u.groupby("codice_fiscale").agg(
        contracts=("cig", "nunique"),
        active_contracts=("backlog_eur", lambda s: int((s > 0).sum())),
        awarded_eur=("amount_share_eur", "sum"),
        backlog_eur=("backlog_eur", "sum"),
        committed_12m_eur=("committed_12m_eur", "sum"),
    )
    agg["backlog_high_conf_pct"] = u[u["confidence"] == "high"].groupby("codice_fiscale")["backlog_eur"].sum().reindex(agg.index).fillna(0) / agg["backlog_eur"].where(agg["backlog_eur"] > 0)
    defense_backlog = u[u["defense"].isin(["defense_cpv", "defense_buyer"])].groupby("codice_fiscale")["backlog_eur"].sum()
    classified = u[u["defense"] != "unknown"].groupby("codice_fiscale")["backlog_eur"].sum()
    agg["defense_backlog_pct"] = defense_backlog.reindex(agg.index).fillna(0) / classified.reindex(agg.index).where(lambda s: s > 0)
    # how much of the backlog the defense split is actually based on (needs CIG master data)
    agg["classified_backlog_pct"] = classified.reindex(agg.index).fillna(0) / agg["backlog_eur"].where(agg["backlog_eur"] > 0)
    agg["unusable_contracts"] = contracts[contracts["confidence"] == "unusable"].groupby("codice_fiscale").size().reindex(agg.index).fillna(0).astype(int)

    summary = companies.merge(agg, left_on="codice_fiscale", right_index=True, how="left")
    rev = _num(summary["revenue_eur"])
    summary["backlog_cover_years"] = summary["backlog_eur"] / rev
    summary["committed_12m_ratio"] = summary["committed_12m_eur"] / rev
    summary["as_of"] = as_of.date()
    return contracts, summary.sort_values("backlog_eur", ascending=False)


# --------------------------------------------------------------------------- CLI

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--companies", default="companies.csv", help="CSV with name, codice_fiscale, revenue_eur, revenue_year")
    ap.add_argument("--mode", choices=["full", "increments"], default="increments",
                    help="full = complete history (several GB); increments = monthly updates only")
    ap.add_argument("--since", help="first monthly increment to use, YYYY-MM (increments mode)")
    ap.add_argument("--cig-years", type=int, nargs="*", default=[],
                    help="years of CIG master data to load (buyer, CPV, object, planned duration)")
    ap.add_argument("--cig-increments", action="store_true", help="also load the latest CIG monthly increments")
    ap.add_argument("--as-of", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--out", default="out")
    ap.add_argument("--excel-it", action="store_true", help="write CSVs for Italian Excel (; separator, , decimals)")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    companies = pd.read_csv(args.companies, dtype={"codice_fiscale": str})
    companies["codice_fiscale"] = companies["codice_fiscale"].str.strip().str.zfill(11)
    raw, out = Path(args.raw), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    sess = _session()
    paths = Paths(
        winners=fetch_dataset(sess, "aggiudicatari", args.mode, args.since, raw),
        awards=fetch_dataset(sess, "aggiudicazioni", args.mode, args.since, raw),
        starts=fetch_dataset(sess, "avvio-contratto", args.mode, args.since, raw),
        ends=fetch_dataset(sess, "fine-contratto", args.mode, args.since, raw),
        progress=fetch_dataset(sess, "stati-avanzamento", args.mode, args.since, raw),
        cig=fetch_cig_master(sess, args.cig_years, args.cig_increments, raw),
    )
    data = load(paths, set(companies["codice_fiscale"]))
    contracts, summary = build(data, companies, pd.Timestamp(args.as_of))

    kw = {"sep": ";", "decimal": ","} if args.excel_it else {}
    contracts.to_csv(out / "contracts.csv", index=False, **kw)
    summary.to_csv(out / "company_summary.csv", index=False, **kw)
    log.info("wrote %s and %s", out / "contracts.csv", out / "company_summary.csv")

    show = summary[["name", "contracts", "active_contracts", "backlog_eur", "committed_12m_eur",
                    "backlog_cover_years", "backlog_high_conf_pct", "defense_backlog_pct", "classified_backlog_pct"]]
    with pd.option_context("display.float_format", "{:,.2f}".format, "display.width", 160):
        print(show.to_string(index=False))


if __name__ == "__main__":
    main()
