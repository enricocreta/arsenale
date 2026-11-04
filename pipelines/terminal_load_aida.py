"""Load an AIDA export (Bureau van Dijk) into data/terminal/signals.csv.

Reads the 'Risultati' sheet. Values in thousands of EUR are converted to EUR. Keeps, per firm:
codice fiscale, partita IVA, revenue and its year, headcount, capex (cash-flow 'Investimenti' in
tangible fixed assets, when filed), ATECO 2007, and the Global Ultimate Owner with its country.

    python pipelines/terminal_load_aida.py export.xlsx
"""
from __future__ import annotations

import csv
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "terminal" / "signals.csv"
MISSING = {None, "", "n.d.", "n.s.", "n.a.", "-"}


def col(headers: list[str], *pats: str) -> int | None:
    for i, h in enumerate(headers):
        hl = (h or "").lower().replace("\n", " | ")
        if all(re.search(p, hl) for p in pats):
            return i
    return None


def num(v, scale: float = 1.0) -> float | None:
    if v in MISSING:
        return None
    try:
        return float(str(v).replace(".", "").replace(",", ".")) * scale if isinstance(v, str) else float(v) * scale
    except ValueError:
        return None


def excel_date(v) -> date | None:
    if isinstance(v, (int, float)):
        return date(1899, 12, 30) + timedelta(days=int(v))
    if hasattr(v, "year"):
        return v
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(v or ""))
    return date(int(m[3]), int(m[2]), int(m[1])) if m else None


def main(path: str) -> int:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["Risultati"] if "Risultati" in wb.sheetnames else wb.worksheets[-1]
    rows = list(ws.iter_rows(values_only=True))
    h = [str(x or "") for x in rows[0]]
    thousands = lambda i: 1000.0 if i is not None and "migl" in h[i].lower() else 1.0  # noqa: E731
    c = {
        "name": col(h, r"ragione sociale"), "cf": col(h, r"codice fiscale"), "piva": col(h, r"partita iva"),
        "close": col(h, r"chiusura bilancio"), "rev": col(h, r"ricavi delle vendite", r"ultimo"),
        "emp": col(h, r"dipendenti"), "capex": col(h, r"immobilizzazioni materiali: \(investimenti\)", r"ultimo"),
        "ateco": col(h, r"ateco"), "guo": col(h, r"guo nome"), "guo_cc": col(h, r"guo codice iso"),
    }
    out = []
    for r in rows[1:]:
        cf = str(r[c["cf"]] or "").strip()
        if not cf:
            continue
        g = lambda k: r[c[k]] if c[k] is not None else None  # noqa: E731
        close = excel_date(g("close"))
        capex = num(g("capex"), thousands(c["capex"]))
        out.append({
            "name": g("name"), "codice_fiscale": cf.zfill(11) if cf.isdigit() else cf,
            "vat": str(g("piva") or "").strip(), "revenue_eur": num(g("rev"), thousands(c["rev"])),
            "revenue_year": close.year if close else "", "headcount": num(g("emp")),
            "capex_eur": abs(capex) if capex is not None else "", "open_production_roles": "",
            "reported_backlog_eur": "", "announced_capacity_eur": "", "announced_capacity_date": "",
            "ateco": str(g("ateco") or "").strip(), "guo_name": (g("guo") or "") if g("guo") not in MISSING else "",
            "guo_country": (g("guo_cc") or "") if g("guo_cc") not in MISSING else "",
            "source_notes": f"AIDA {date.today():%Y-%m}",
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    print(f"{len(out)} firms -> {OUT}; revenue {sum(1 for x in out if x['revenue_eur'])}, "
          f"capex {sum(1 for x in out if x['capex_eur'] != '')}, GUO {sum(1 for x in out if x['guo_country'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
