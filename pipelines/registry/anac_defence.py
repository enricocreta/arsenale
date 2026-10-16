"""Italian defence suppliers from ANAC open data (dati.anticorruzione.it).

TED misses most Italian defence awards: they are published nationally. This script:

1. streams the monthly CIG files (one row per tender lot) and keeps the lots bought by a defence
   buyer (Ministero della Difesa and its commands) or classified under a military CPV group;
2. streams the award-winners file and keeps the winners of those lots;
3. aggregates one row per tax code.

Each monthly zip is deleted once filtered, so disk use stays small. Matching is on the tax code.

    python pipelines/registry/anac_defence.py --years 2024 2025 2026

Output: data/registry/anac_defence.csv. Filtered intermediates are cached in data/raw/anac/.
"""
from __future__ import annotations

import argparse
import csv
import io
import logging
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from registry.ted_winners import is_industrial  # noqa: E402
from backlog_pipeline import (  # noqa: E402
    BASE, DEFENSE_BUYER_KEYWORDS, DEFENSE_CPV_PREFIXES, EXCLUDED_ROLES, NOT_DEFENSE_BUYER, UA,
)

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "anac"
OUT = ROOT / "data" / "registry" / "anac_defence.csv"
CHUNK = 200_000
CIG_COLS = ["cig", "oggetto_lotto", "oggetto_principale_contratto", "denominazione_amministrazione_appaltante",
            "cod_cpv", "importo_lotto", "data_pubblicazione"]
WIN_COLS = ["cig", "ruolo", "codice_fiscale", "denominazione", "tipo_soggetto"]

log = logging.getLogger("anac")


def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def resources(sess: requests.Session, dataset: str) -> list[dict]:
    r = sess.get(f"{BASE}/api/3/action/package_show", params={"id": dataset}, timeout=60)
    r.raise_for_status()
    return sorted((x for x in r.json()["result"]["resources"]
                   if x.get("format") == "CSV" and str(x.get("url", "")).endswith(".zip")),
                  key=lambda x: x["name"])


def download(sess: requests.Session, url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    for attempt in range(3):
        try:
            with sess.get(url, stream=True, timeout=180) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for block in r.iter_content(1 << 20):
                        fh.write(block)
            tmp.rename(dest)
            return dest
        except requests.RequestException as e:
            log.warning("retry %s after %s", url, e)
    raise RuntimeError(f"could not download {url}")


def read_chunks(path: Path, usecols: list[str]):
    with zipfile.ZipFile(path) as z:
        for member in z.namelist():
            if not member.lower().endswith(".csv"):
                continue
            with z.open(member) as raw:
                fh = io.TextIOWrapper(raw, encoding="utf-8", errors="replace")
                header = [c.lower() for c in pd.read_csv(z.open(member), sep=";", nrows=0).columns]
                cols = [c for c in usecols if c in header]
                for chunk in pd.read_csv(fh, sep=";", dtype=str, chunksize=CHUNK, on_bad_lines="skip",
                                         usecols=lambda c: c.lower() in cols):
                    chunk.columns = [c.lower() for c in chunk.columns]
                    yield chunk


def is_defence(df: pd.DataFrame) -> pd.Series:
    buyer = df["denominazione_amministrazione_appaltante"].fillna("").str.upper()
    by_buyer = buyer.str.contains("|".join(DEFENSE_BUYER_KEYWORDS), regex=True) & \
        ~buyer.str.contains("|".join(NOT_DEFENSE_BUYER), regex=True)
    by_cpv = df["cod_cpv"].fillna("").str.startswith(DEFENSE_CPV_PREFIXES)
    return by_buyer | by_cpv


def filter_cig(sess: requests.Session, years: list[int]) -> Path:
    out = RAW / "defence_cig.csv"
    done_file = RAW / "cig_done.txt"
    done = set(done_file.read_text().split()) if done_file.exists() else set()
    RAW.mkdir(parents=True, exist_ok=True)
    for y in years + ["increments"]:
        try:
            # yearly files exist only for closed years; the current year comes as monthly increments
            res = resources(sess, "cig" if y == "increments" else f"cig-{y}")
        except requests.HTTPError:
            log.warning("no CIG dataset for %s", y)
            continue
        for x in res:
            if x["name"] in done:
                continue
            z = download(sess, x["url"], RAW / "tmp" / Path(x["url"]).name)
            kept = 0
            for chunk in read_chunks(z, CIG_COLS):
                hit = chunk[is_defence(chunk)]
                if len(hit):
                    hit.reindex(columns=CIG_COLS).to_csv(out, mode="a", header=not out.exists(), index=False)
                    kept += len(hit)
            z.unlink()
            done.add(x["name"])
            done_file.write_text("\n".join(sorted(done)))
            log.info("%s: kept %d defence lots", x["name"], kept)
    return out


def filter_winners(sess: requests.Session, cigs: set[str], refresh: bool = False) -> Path:
    out = RAW / "defence_winners.csv"
    if out.exists() and not refresh:
        return out
    full = [x for x in resources(sess, "aggiudicatari") if x["name"] == "aggiudicatari_csv"]
    monthly = [x for x in resources(sess, "aggiudicatari") if x["name"][:8].isdigit()]
    frames = []
    for x in full + monthly:
        z = download(sess, x["url"], RAW / "tmp" / Path(x["url"]).name)
        for chunk in read_chunks(z, WIN_COLS):
            frames.append(chunk[chunk["cig"].isin(cigs)])
        z.unlink()
        log.info("%s: %d winner rows so far", x["name"], sum(len(f) for f in frames))
    pd.concat(frames).to_csv(out, index=False)
    return out


def aggregate(cig_path: Path, win_path: Path) -> list[dict]:
    lots = pd.read_csv(cig_path, dtype=str).drop_duplicates("cig", keep="last").set_index("cig")
    w = pd.read_csv(win_path, dtype=str)
    w = w[~w["ruolo"].fillna("").isin(EXCLUDED_ROLES)].drop_duplicates(["cig", "codice_fiscale"])
    firms: dict[str, dict] = {}
    cpv: dict[str, Counter] = defaultdict(Counter)
    for r in w.itertuples(index=False):
        cf = str(r.codice_fiscale or "").strip().upper()
        if not cf or cf == "NAN":
            continue
        lot = lots.loc[r.cig] if r.cig in lots.index else None
        f = firms.setdefault(cf, {"name": str(r.denominazione).strip(), "awards": 0, "supply_awards": 0,
                                  "value": 0.0, "buyers": Counter(), "first": "9999", "last": "0000",
                                  "foreign": str(r.tipo_soggetto or "").upper().startswith("ESTER")})
        f["awards"] += 1
        if lot is not None:
            f["industrial_awards"] = f.get("industrial_awards", 0) + is_industrial([str(lot["cod_cpv"] or "")])
            f["supply_awards"] += str(lot["oggetto_principale_contratto"]).upper().startswith("FORNITUR")
            try:
                f["value"] += float(str(lot["importo_lotto"]).replace(",", "."))
            except ValueError:
                pass
            f["buyers"][str(lot["denominazione_amministrazione_appaltante"])[:60]] += 1
            day = str(lot["data_pubblicazione"])[:10]
            if day[:2] == "20":
                f["first"], f["last"] = min(f["first"], day), max(f["last"], day)
            c = str(lot["cod_cpv"] or "")
            if c and c != "nan":
                cpv[cf][c[:5]] += 1
    rows = []
    for cf, f in firms.items():
        vat = f"IT{cf}" if cf.isdigit() and len(cf) == 11 else ""
        rows.append({
            "name": f["name"], "country": "IT" if not f["foreign"] else "", "vat": vat, "tax_code": cf,
            "awards": f["awards"], "industrial_awards": f.get("industrial_awards", 0),
            "supply_awards": f["supply_awards"], "awarded_value_eur": round(f["value"]),
            "cpv5": ";".join(c for c, _ in cpv[cf].most_common(8)),
            "top_buyers": ";".join(b for b, _ in f["buyers"].most_common(3)),
            "first_award": "" if f["first"] == "9999" else f["first"],
            "last_award": "" if f["last"] == "0000" else f["last"],
        })
    rows.sort(key=lambda r: -r["awarded_value_eur"])
    return rows


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=int, nargs="+", default=[2024, 2025])
    ap.add_argument("--refresh-winners", action="store_true", help="re-read the winners file (new lots added)")
    args = ap.parse_args()
    sess = session()
    cig_path = filter_cig(sess, args.years)
    cigs = set(pd.read_csv(cig_path, dtype=str, usecols=["cig"])["cig"])
    log.info("%d defence lots", len(cigs))
    rows = aggregate(cig_path, filter_winners(sess, cigs, refresh=args.refresh_winners))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    log.info("%d firms -> %s", len(rows), OUT.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
