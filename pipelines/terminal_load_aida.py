"""Load an AIDA export (Bureau van Dijk) into data/terminal/signals.csv.

Reads the 'Risultati' sheet. Values in thousands of EUR are converted to EUR. Per firm it keeps
whatever columns the export has, matched by header (Italian AIDA labels):

  identity     ragione sociale, codice fiscale, partita IVA, provincia, ATECO 2007, descrizione attività
  P&L          ricavi delle vendite (last year, -1, -2), EBITDA
  balance      posizione finanziaria netta, totale patrimonio netto, immobilizzazioni materiali (last, -1)
  cash flow    immobilizzazioni materiali: (investimenti) = capex
  people       dipendenti (last, -1, -2)
  ownership    GUO nome / paese / tipo; azionisti nome / tipo / paese / % (one row per shareholder:
               AIDA puts the 2nd, 3rd... shareholder on continuation rows without a tax code)

Rows are merged into the existing signals.csv by tax code: a new export adds columns without
erasing what an earlier export or a manual edit filled in.

    python pipelines/terminal_load_aida.py export_A.xlsx
    python pipelines/terminal_load_aida.py export_B.xlsx --universe   # firms not in public tenders

--universe also writes data/terminal/aida_universe.csv: those firms enter the Terminal even if they
never won a public contract (subcontractors of the primes, typically).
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
UNIVERSE = ROOT / "data" / "terminal" / "aida_universe.csv"
MISSING = {None, "", "n.d.", "n.s.", "n.a.", "-"}
FIELDS = ["name", "codice_fiscale", "vat", "province", "revenue_eur", "revenue_year", "revenue_y1_eur",
          "revenue_y2_eur", "ebitda_eur", "net_debt_eur", "equity_eur", "headcount", "headcount_y1", "headcount_y2",
          "capex_eur", "tangible_assets_eur", "tangible_assets_y1_eur", "open_production_roles",
          "reported_backlog_eur", "announced_capacity_eur", "announced_capacity_date", "ateco", "guo_name",
          "guo_country", "guo_type", "shareholders", "description", "source_notes"]


def period(h: str) -> int | None:
    """0 = last available year, 1 = year -1, 2 = year -2; None for a column that is not a time series."""
    hl = h.lower()
    if "ultimo anno" in hl:
        return 0
    m = re.search(r"anno\s*-\s*(\d)", hl)
    return int(m[1]) if m else None


def col(headers: list[str], *pats: str, per: int | None = None, avoid: str | None = None) -> int | None:
    for i, h in enumerate(headers):
        hl = (h or "").lower().replace("\n", " | ")
        if avoid and re.search(avoid, hl):
            continue
        if per is not None and period(h or "") != per:
            continue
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


def text(v) -> str:
    return "" if v in MISSING else str(v).strip()


def first(*idx: int | None) -> int | None:
    return next((i for i in idx if i is not None), None)


def holders(names: str, types: str, ccs: str, pcts: str, keep: int = 10) -> list[tuple[str, str, str, str]]:
    """Shareholders, one per line in the cell (newer exports) or one per continuation row (older ones)."""
    if not names or names.lower().startswith("there is no"):
        return []
    cols = [x.split("\n") for x in (names, types, ccs, pcts)]
    n = len(cols[0])
    cols = [c + [""] * (n - len(c)) for c in cols]
    clean = lambda v: "" if v.strip() in MISSING or v.strip() == "NG" else v.strip()  # noqa: E731
    return [tuple(clean(c[i]) for c in cols) for i in range(n) if clean(cols[0][i])][:keep]


def columns(h: list[str]) -> dict[str, int | None]:
    tangible = r"immobilizzazioni materiali"
    not_flow = r"investimenti|disinvestimenti|destinate alla vendita|ammortament"
    return {
        "name": col(h, r"ragione sociale"), "cf": col(h, r"codice fiscale"), "piva": col(h, r"partita iva"),
        "prov": col(h, r"^provincia"), "close": col(h, r"chiusura bilancio"),
        "rev": col(h, r"^ricavi (delle )?vendite", per=0), "rev1": col(h, r"^ricavi (delle )?vendite", per=1),
        "rev2": col(h, r"^ricavi (delle )?vendite", per=2),
        "ebitda": first(col(h, r"^ebitda", r"migl", per=0), col(h, r"^ebitda", r"migl")),
        "pfn": first(col(h, r"posizione finanziaria netta", per=0), col(h, r"posizione finanziaria netta")),
        "equity": first(col(h, r"patrimonio netto", r"migl", per=0, avoid=r"/|%"), col(h, r"patrimonio netto", r"migl")),
        "emp": first(col(h, r"^dipendenti", per=0), col(h, r"^dipendenti")), "emp1": col(h, r"^dipendenti", per=1),
        "emp2": col(h, r"^dipendenti", per=2),
        "capex": col(h, r"immobilizzazioni materiali: \(investimenti\)", per=0),
        "tang": col(h, tangible, r"migl", per=0, avoid=not_flow), "tang1": col(h, tangible, r"migl", per=1, avoid=not_flow),
        "ateco": col(h, r"ateco"), "desc": col(h, r"descrizione|trade description|attivit. principale|prodotti e servizi"),
        "guo": col(h, r"guo", r"nome"), "guo_cc": col(h, r"guo", r"iso|paese"), "guo_type": col(h, r"guo", r"tipo"),
        "sh": col(h, r"azionist", r"nome"), "sh_type": col(h, r"azionist", r"tipo"),
        "sh_cc": col(h, r"azionist", r"iso|paese"), "sh_pct": col(h, r"azionist", r"%|diretta|quota"),
    }


def read_export(path: str) -> tuple[list[dict], dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["Risultati"] if "Risultati" in wb.sheetnames else wb.worksheets[-1]
    rows = list(ws.iter_rows(values_only=True))
    h = [str(x or "") for x in rows[0]]
    c = columns(h)
    k = lambda i: 1000.0 if i is not None and "migl" in h[i].lower() else 1.0  # noqa: E731
    out: list[dict] = []
    for r in rows[1:]:
        g = lambda key: r[c[key]] if c[key] is not None and c[key] < len(r) else None  # noqa: E731
        cf = text(g("cf"))
        holder = text(g("sh"))
        if not cf:
            if out and holder and not text(g("name")):          # continuation row: more shareholders
                out[-1]["_sh"] += holders(holder, text(g("sh_type")), text(g("sh_cc")), text(g("sh_pct")))
            continue
        close = excel_date(g("close"))
        capex = num(g("capex"), k(c["capex"]))
        row = {
            "name": text(g("name")), "codice_fiscale": cf.zfill(11) if cf.isdigit() else cf,
            "vat": text(g("piva")), "province": text(g("prov")),
            "revenue_eur": num(g("rev"), k(c["rev"])), "revenue_year": close.year if close else "",
            "revenue_y1_eur": num(g("rev1"), k(c["rev1"])), "revenue_y2_eur": num(g("rev2"), k(c["rev2"])),
            "ebitda_eur": num(g("ebitda"), k(c["ebitda"])), "net_debt_eur": num(g("pfn"), k(c["pfn"])),
            "equity_eur": num(g("equity"), k(c["equity"])), "headcount": num(g("emp")),
            "headcount_y1": num(g("emp1")), "headcount_y2": num(g("emp2")),
            "capex_eur": abs(capex) if capex is not None else None,
            "tangible_assets_eur": num(g("tang"), k(c["tang"])), "tangible_assets_y1_eur": num(g("tang1"), k(c["tang1"])),
            "ateco": text(g("ateco")), "guo_name": text(g("guo")), "guo_country": text(g("guo_cc")),
            "guo_type": text(g("guo_type")), "description": text(g("desc"))[:600],
            "source_notes": f"AIDA {date.today():%Y-%m}",
            "_sh": holders(holder, text(g("sh_type")), text(g("sh_cc")), text(g("sh_pct"))),
        }
        out.append(row)
    for row in out:
        sh = row.pop("_sh")
        row["shareholders"] = ";".join("|".join(x.replace("|", "/").replace(";", ",") for x in s) for s in sh)
    return out, c


def merge(new: list[dict], path: Path) -> list[dict]:
    """Update existing rows by tax code; a blank in the new export never erases an old value."""
    old: dict[str, dict] = {}
    order: list[str] = []
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                key = (r.get("codice_fiscale") or "").strip()
                key = key.zfill(11) if key.isdigit() else key
                old[key] = r
                order.append(key)
    for r in new:
        key = r["codice_fiscale"]
        cur = old.get(key)
        if cur is None:
            old[key] = {k: ("" if v is None else v) for k, v in r.items()}
            order.append(key)
            continue
        for k, v in r.items():
            if v not in (None, "") and (k != "source_notes" or not cur.get(k)):
                cur[k] = v
    return [old[k] for k in order]


def write(rows: list[dict], path: Path, fields: list[str]) -> None:
    extra = [k for r in rows for k in r if k not in fields]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields + list(dict.fromkeys(extra)), extrasaction="ignore")
        w.writeheader()
        w.writerows({k: ("" if v is None else v) for k, v in r.items()} for r in rows)


def main(path: str, universe: bool = False) -> int:
    new, c = read_export(path)
    found = sorted(k for k, v in c.items() if v is not None)
    missing = sorted(k for k, v in c.items() if v is None)
    write(merge(new, OUT), OUT, FIELDS)
    n = lambda k: sum(1 for x in new if x.get(k) not in (None, ""))  # noqa: E731
    print(f"{len(new)} firms -> {OUT}; revenue {n('revenue_eur')}, 3y revenue {n('revenue_y2_eur')}, "
          f"EBITDA {n('ebitda_eur')}, PFN {n('net_debt_eur')}, capex {n('capex_eur')}, GUO {n('guo_country')}, "
          f"shareholders {n('shareholders')}, description {n('description')}")
    print(f"columns found: {', '.join(found)}")
    if missing:
        print(f"columns not in this export: {', '.join(missing)}")
    if universe:
        keep = ["name", "codice_fiscale", "vat", "province", "ateco", "description"]
        write(merge([{k: r[k] for k in keep} for r in new], UNIVERSE), UNIVERSE, keep)
        print(f"universe: {len(new)} firms -> {UNIVERSE}")
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    raise SystemExit(main(args[0], universe="--universe" in sys.argv))
