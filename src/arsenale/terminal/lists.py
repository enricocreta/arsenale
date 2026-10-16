"""A client's supplier list: read it, match each line to the registry."""
from __future__ import annotations

import re

from ..content_check.bom import BomError, _rows_from_bytes, parse_number
from ..registry import Registry, norm_vat
from ..rules import normalize_country

FIELDS = {
    "vat": [r"\bvat\b", r"partita\s*iva", r"p\.?\s*iva", r"tax\s*(id|code)", r"codice\s*fiscale"],
    "country": [r"country", r"paese", r"nazione"],
    "spend": [r"spend", r"spesa", r"amount", r"importo", r"value", r"valore", r"acquistato", r"turnover"],
    "category": [r"categor", r"commodity", r"merceolog", r"family"],
    "name": [r"supplier", r"vendor", r"fornitore", r"ragione\s*sociale", r"company", r"azienda", r"\bname\b",
             r"\bnome\b"],
}
MAX_ROWS = 10000


def _map(headers: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for fld, pats in FIELDS.items():
        for i, h in enumerate(headers):
            if i in out.values():
                continue
            if any(re.search(p, h, re.I) for p in pats):
                out[fld] = i
                break
    return out


def parse_list(data: bytes, filename: str) -> list[dict]:
    rows, _ = _rows_from_bytes(data, filename)
    for hi, r in enumerate(rows[:20]):
        m = _map([str(c or "").strip() for c in r])
        if "name" in m or "vat" in m:
            break
    else:
        raise BomError("No header row found. The list needs a column for the supplier name or VAT number.")
    out = []
    for i, r in enumerate(rows[hi + 1:], start=hi + 2):
        cell = lambda k: (str(r[m[k]]).strip() if k in m and m[k] < len(r) and r[m[k]] is not None else "")  # noqa: E731
        name, vat = cell("name"), cell("vat")
        if not name and not vat:
            continue
        out.append({"row": i, "name": name, "vat": vat, "country": normalize_country(cell("country")) or "",
                    "spend": parse_number(cell("spend")), "category": cell("category")})
        if len(out) >= MAX_ROWS:
            break
    if not out:
        raise BomError("The list has a header but no suppliers under it.")
    return out


def match_list(lines: list[dict], registry: Registry) -> list[dict]:
    for ln in lines:
        vat = ln["vat"]
        if vat and vat.isdigit() and len(vat) == 11 and ln["country"] in ("", "IT"):
            vat = "IT" + vat
        m = registry.match(ln["name"], norm_vat(vat) if vat else None, ln["country"] or None)
        hit = m.supplier if m.confident else None
        if hit and ln["country"] and hit.country != ln["country"]:
            hit = None   # same name, other country: not the same firm
        ln |= {"firm_id": hit.id if hit else "", "method": m.method if hit else "none", "score": m.score,
               "candidates": [c for c, _ in m.candidates][:3] if not hit else []}
    return lines
