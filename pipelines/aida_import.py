"""
Terminal v0 - AIDA importer.

Reads an Excel export from AIDA (Bureau van Dijk, Italian company accounts) and fills
signals.csv with figures taken straight from the filed accounts:

  revenue_eur   sales revenue, latest available year
  revenue_year  that year
  headcount     employees, latest available year
  capex_eur     (tangible fixed assets this year - last year) + depreciation of tangible assets

Matching is on partita IVA (falls back to codice fiscale). Columns you fill by hand
(reported_backlog_eur, open_production_roles, announced capacity) are never overwritten.

Export from AIDA with at least: company name, partita IVA, sales revenue (last year and the
year before), employees, total tangible fixed assets (two years), depreciation of tangible
fixed assets. Italian or English headers both work; units (EUR, thousand EUR, million EUR)
are read from the header.

Usage
  python aida_import.py export_aida.xlsx --signals signals.csv --add-to-companies companies.csv
"""
from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

import pandas as pd

# Header patterns, Italian and English. Order matters: the first match wins.
FIELDS = {
    "name": [r"ragione sociale", r"company name", r"^nome"],
    "vat": [r"partita iva", r"vat (number|code)", r"p\.? ?iva"],
    "cf": [r"codice fiscale", r"tax code", r"fiscal code"],
    "revenue": [r"ricavi (delle )?vendite", r"sales revenue", r"operating revenue", r"^ricavi", r"turnover"],
    "employees": [r"dipendenti", r"employees"],
    # depreciation before fixed assets: its header also contains "immobilizzazioni materiali"
    "dep": [r"ammortament\w* (delle )?immobilizzazioni materiali", r"depreciation of tangible",
            r"amm\.? immob\.? materiali"],
    "tfa": [r"(totale )?immobilizzazioni materiali", r"tangible fixed assets", r"tangible assets"],
    "year": [r"^ultimo anno disp\w*\.?$", r"^last avail\w*\.? (yr|year)\.?$", r"^anno di bilancio", r"^year$"],
}
MISSING = {"n.d.", "n.s.", "n.a.", "nd", "na", "-", "", "n.v."}


def norm(s: object) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def period(header: str) -> int | None:
    """0 = latest available year, 1 = the year before, None = not a period column."""
    h = norm(header)
    if re.search(r"(anno|year|yr)\s*-\s*1\b", h) or re.search(r"\bt\s*-\s*1\b", h):
        return 1
    if re.search(r"(anno|year|yr)\s*-\s*[2-9]\b", h):
        return None  # older years are not used
    if re.search(r"ultimo anno|last avail|\blast\b", h):
        return 0
    return None


def unit(header: str) -> float:
    h = norm(header)
    if re.search(r"migl|th(ousand)?\.? ?eur|k ?eur|eur ?000", h):
        return 1e3
    if re.search(r"\bmil\w*\.? ?eur|m ?eur|mln", h):
        return 1e6
    return 1.0


def find_header_row(raw: pd.DataFrame) -> int:
    """AIDA exports start with title rows; the header is the first row naming the VAT column."""
    for i in range(min(len(raw), 40)):
        cells = " | ".join(norm(c) for c in raw.iloc[i].tolist())
        if re.search(r"partita iva|vat (number|code)|codice fiscale|tax code", cells):
            return i
    raise ValueError("no header row with a partita IVA / VAT number column found in the first 40 rows")


def map_columns(columns: list[str]) -> dict[tuple[str, int | None], str]:
    out: dict[tuple[str, int | None], str] = {}
    for col in columns:
        h = norm(col)
        for field, pats in FIELDS.items():
            if any(re.search(p, h) for p in pats):
                key = (field, period(col) if field in {"revenue", "employees", "tfa", "dep"} else None)
                if field in {"revenue", "employees", "tfa", "dep"} and key[1] is None:
                    # a single-period column without a label is treated as the latest year
                    if not re.search(r"anno|year|yr", h):
                        key = (field, 0)
                    else:
                        break
                out.setdefault(key, col)
                break
    return out


def to_num(s: pd.Series, factor: float) -> pd.Series:
    clean = s.astype(str).str.strip()
    clean = clean.where(~clean.str.lower().isin(MISSING))
    # Italian number format: dots group thousands (12.450 = 12450), comma is the decimal mark
    grouped = clean.str.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", na=False)
    clean = clean.where(~grouped, clean.str.replace(".", "", regex=False))
    clean = clean.str.replace(",", ".", regex=False)
    return pd.to_numeric(clean, errors="coerce") * factor


def clean_id(s: pd.Series) -> pd.Series:
    """IT01396190934 / 1396190934 / '01396190934 ' -> 01396190934. Personal tax codes pass through."""
    x = s.astype(str).str.upper().str.replace(r"[^0-9A-Z]", "", regex=True)
    x = x.str.replace(r"^IT(?=\d{11}$)", "", regex=True)
    x = x.where(~x.isin(["", "NAN", "ND", "NONE"]))
    short = x.str.fullmatch(r"\d{1,10}", na=False)  # leading zeros lost by Excel
    return x.where(~short, x.str.zfill(11))


def read_aida(path: Path, sheet: str | int = 0) -> tuple[pd.DataFrame, list[str]]:
    raw = pd.read_excel(path, sheet_name=sheet, header=None, dtype=str)
    hdr = find_header_row(raw)
    df = raw.iloc[hdr + 1:].copy()
    df.columns = [str(c) for c in raw.iloc[hdr].tolist()]
    df = df.dropna(how="all")
    cols = map_columns(list(df.columns))
    warnings = []

    def col(field, per=None):
        return cols.get((field, per))

    if not col("vat") and not col("cf"):
        raise ValueError("export has neither a partita IVA nor a codice fiscale column")
    for need, per in [("revenue", 0), ("employees", 0), ("tfa", 0), ("tfa", 1), ("dep", 0)]:
        if not col(need, per):
            warnings.append(f"missing column: {need} ({'latest year' if per == 0 else 'year before'})")

    out = pd.DataFrame(index=df.index)
    out["name"] = df[col("name")].astype(str).str.strip() if col("name") else pd.NA
    vat = clean_id(df[col("vat")]) if col("vat") else pd.Series(pd.NA, index=df.index)
    cf = clean_id(df[col("cf")]) if col("cf") else pd.Series(pd.NA, index=df.index)
    out["codice_fiscale"] = vat.fillna(cf)
    num = lambda f, p: to_num(df[col(f, p)], unit(col(f, p))) if col(f, p) else pd.Series(float("nan"), index=df.index)
    out["revenue_eur"] = num("revenue", 0)
    out["headcount"] = num("employees", 0)
    capex = num("tfa", 0) - num("tfa", 1) + num("dep", 0)
    out["capex_eur"] = capex.clip(lower=0)
    out["capex_negative"] = capex < 0  # disposals or impairments larger than investment
    if col("year"):
        out["revenue_year"] = pd.to_numeric(df[col("year")].astype(str).str.extract(r"(\d{4})")[0], errors="coerce")
    else:
        m = re.search(r"(20\d{2})", col("revenue", 0) or "")
        out["revenue_year"] = int(m.group(1)) if m else pd.NA
        if not m:
            warnings.append("no year column: revenue_year left empty")
    bad = out["codice_fiscale"].isna()
    if bad.any():
        warnings.append(f"{int(bad.sum())} rows without a usable partita IVA or codice fiscale were skipped")
    return out[~bad].drop_duplicates("codice_fiscale", keep="first"), warnings


SIGNAL_COLS = ["name", "codice_fiscale", "revenue_eur", "revenue_year", "reported_backlog_eur", "headcount",
               "open_production_roles", "capex_eur", "announced_capacity_eur", "announced_capacity_date",
               "input_status", "source_notes"]
AIDA_COLS = ["revenue_eur", "revenue_year", "headcount", "capex_eur"]


def upsert(signals_path: Path, aida: pd.DataFrame, source: str) -> tuple[pd.DataFrame, int, int]:
    if signals_path.exists():
        sig = pd.read_csv(signals_path, dtype={"codice_fiscale": str})
        sig["codice_fiscale"] = clean_id(sig["codice_fiscale"])
    else:
        sig = pd.DataFrame(columns=SIGNAL_COLS)
    for c in SIGNAL_COLS:
        if c not in sig:
            sig[c] = pd.NA
    sig = sig.set_index("codice_fiscale")
    a = aida.set_index("codice_fiscale")
    updated = a.index.intersection(sig.index)
    added = a.index.difference(sig.index)
    for c in AIDA_COLS:
        sig[c] = sig[c].astype("object")
        sig.loc[updated, c] = a.loc[updated, c].where(a.loc[updated, c].notna(), sig.loc[updated, c])
    note = f"AIDA {source} ({date.today().isoformat()})"
    sig.loc[updated, "source_notes"] = note
    sig.loc[updated, "input_status"] = "verified"
    new = a.loc[added, ["name"] + AIDA_COLS].copy()
    new["input_status"], new["source_notes"] = "verified", note
    sig = pd.concat([sig, new])
    sig.index.name = "codice_fiscale"
    return sig.reset_index()[SIGNAL_COLS], len(updated), len(added)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="AIDA .xlsx export")
    ap.add_argument("--sheet", default=0)
    ap.add_argument("--signals", default="signals.csv")
    ap.add_argument("--add-to-companies", help="also append new companies to this companies.csv for the backlog pipeline")
    a = ap.parse_args()

    aida, warnings = read_aida(Path(a.export), a.sheet)
    for w in warnings:
        print("warning:", w)
    sig, n_up, n_new = upsert(Path(a.signals), aida, Path(a.export).name)
    sig.to_csv(a.signals, index=False)
    print(f"{len(aida)} companies read · {n_up} updated · {n_new} added -> {a.signals}")
    neg = aida[aida["capex_negative"]]
    if len(neg):
        print("capex came out negative (set to 0, check disposals):", ", ".join(neg["name"].astype(str)))

    if a.add_to_companies:
        cp = Path(a.add_to_companies)
        comp = pd.read_csv(cp, dtype={"codice_fiscale": str}) if cp.exists() else pd.DataFrame(
            columns=["name", "codice_fiscale", "revenue_eur", "revenue_year"])
        comp["codice_fiscale"] = clean_id(comp["codice_fiscale"])
        missing = aida[~aida["codice_fiscale"].isin(comp["codice_fiscale"])]
        comp = pd.concat([comp, missing[["name", "codice_fiscale", "revenue_eur", "revenue_year"]]], ignore_index=True)
        comp.to_csv(cp, index=False)
        print(f"{len(missing)} companies added to {cp}")


if __name__ == "__main__":
    main()
