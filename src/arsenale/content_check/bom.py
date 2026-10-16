"""Read a bill of materials from Excel or CSV, whatever the client's column names."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from openpyxl import load_workbook

MAX_ROWS = 5000

# field -> header patterns (English and Italian); first match wins, most specific first
FIELDS: dict[str, list[str]] = {
    "supplier_vat": [r"supplier.*(vat|tax)", r"(vat|p\.?\s?iva|partita iva).*(fornitore|supplier)?", r"^vat$"],
    "extended_cost": [r"(total|extended|line).*(cost|price|value)", r"(costo|prezzo|valore).*(totale|riga)",
                      r"^(importo|totale|amount|value|valore)$"],
    "unit_cost": [r"unit.*(cost|price)", r"(cost|price).*unit", r"(costo|prezzo).*unit", r"^(cost|price|costo|prezzo)$"],
    "quantity": [r"^(qty|q\.?ty|quantity|quantit[aà]|qt[aà]|q\.?t[aà]|pcs|pezzi|n\.?\s?pezzi)$", r"quant"],
    "part_number": [r"part\s*(no|number|n|#)", r"^p/?n$", r"codice", r"^(item|articolo|code|sku)$"],
    "description": [r"descr", r"part name", r"^(component|componente|item description|name|nome)$"],
    "origin": [r"origin", r"^coo$", r"made in"],
    "manufacturer": [r"manufactur", r"maker", r"produttore", r"costruttore", r"^oem$"],
    "supplier_country": [r"(supplier|vendor|fornitore).*(country|paese|nazione)",
                         r"(country|paese|nazione).*(supplier|vendor|fornitore)", r"^(country|paese|nazione)$"],
    "supplier": [r"supplier", r"vendor", r"fornitore"],
    "category": [r"categor", r"commodity", r"famiglia", r"family"],
    "currency": [r"currency", r"valuta", r"^ccy$"],
}


@dataclass
class BomLine:
    row: int                    # row number in the client's file, for questions back to them
    part_number: str = ""
    description: str = ""
    quantity: float = 1.0
    unit_cost: float | None = None
    extended_cost: float = 0.0
    currency: str = ""
    supplier: str = ""
    supplier_vat: str = ""
    manufacturer: str = ""
    origin: str = ""            # country of origin as the client wrote it
    supplier_country: str = ""  # where the supplier sits: a weak proxy, never treated as origin
    category: str = ""

    @property
    def label(self) -> str:
        return self.description or self.part_number or f"Row {self.row}"


@dataclass
class ParsedBom:
    lines: list[BomLine]
    mapping: dict[str, str]                 # field -> client header
    warnings: list[str] = field(default_factory=list)
    sheet: str = ""


class BomError(ValueError):
    pass


def parse_number(v: object) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    if not s or s.lower() in {"nan", "-", "n/a", "na"}:
        return None
    s = re.sub(r"[€$£\s]|eur|usd", "", s, flags=re.I)
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", s):      # 1.234.567,89
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):    # 1,234,567.89
        s = s.replace(",", "")
    elif re.fullmatch(r"-?\d+,\d+", s):                      # 1234,5
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def map_headers(headers: list[str]) -> dict[str, int]:
    used: set[int] = set()
    out: dict[str, int] = {}
    norm = [re.sub(r"\s+", " ", str(h or "")).strip().lower() for h in headers]
    for fld, pats in FIELDS.items():
        for pat in pats:
            hit = next((i for i, h in enumerate(norm) if h and i not in used and re.search(pat, h)), None)
            if hit is not None:
                out[fld] = hit
                used.add(hit)
                break
    return out


def _rows_from_bytes(data: bytes, filename: str) -> tuple[list[list[object]], str]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        try:
            wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as e:  # corrupt or password-protected workbook
            raise BomError(f"Could not open the workbook: {e}") from e
        best, best_name = [], ""
        for ws in wb.worksheets:  # the sheet with the most filled rows is the BOM
            rows = [list(r) for r in ws.iter_rows(values_only=True, max_row=MAX_ROWS + 50)]
            filled = sum(1 for r in rows if any(c not in (None, "") for c in r))
            if filled > sum(1 for r in best if any(c not in (None, "") for c in r)):
                best, best_name = rows, ws.title
        wb.close()
        return best, best_name
    if name.endswith((".csv", ".txt")):
        text = data.decode("utf-8-sig", errors="replace")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t") if text.strip() else csv.excel
        return [list(r) for r in csv.reader(io.StringIO(text), dialect)], ""
    raise BomError("Upload an Excel (.xlsx) or CSV file.")


def parse_bom(data: bytes, filename: str) -> ParsedBom:
    rows, sheet = _rows_from_bytes(data, filename)
    if not rows:
        raise BomError("The file is empty.")

    header_idx, mapping = None, {}
    for i, r in enumerate(rows[:25]):  # header = first row that names a cost column and an item column
        m = map_headers([str(c) if c is not None else "" for c in r])
        if ("unit_cost" in m or "extended_cost" in m) and ("description" in m or "part_number" in m):
            header_idx, mapping = i, m
            break
    if header_idx is None:
        raise BomError("No header row found. The file needs at least a description or part number column "
                       "and a cost column (unit cost or line total). Download the template to see the layout.")

    headers = [str(c) if c is not None else "" for c in rows[header_idx]]
    warnings: list[str] = []
    lines: list[BomLine] = []

    def cell(r: list[object], fld: str) -> object:
        i = mapping.get(fld)
        return r[i] if i is not None and i < len(r) else None

    def text(r: list[object], fld: str) -> str:
        v = cell(r, fld)
        return "" if v is None else str(v).strip()

    for offset, r in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if not any(c not in (None, "") for c in r):
            continue
        desc, pn = text(r, "description"), text(r, "part_number")
        if re.fullmatch(r"(sub)?total[ei]?|totale", (desc or pn).lower()):
            continue  # client's own total row
        qty = parse_number(cell(r, "quantity"))
        unit = parse_number(cell(r, "unit_cost"))
        ext = parse_number(cell(r, "extended_cost"))
        if qty is None or qty <= 0:
            qty = 1.0
        if ext is None and unit is not None:
            ext = unit * qty
        if ext is None:
            warnings.append(f"Row {offset}: no cost, left out of the calculation.")
            continue
        if ext < 0:
            warnings.append(f"Row {offset}: negative cost, left out.")
            continue
        lines.append(BomLine(
            row=offset, part_number=pn, description=desc, quantity=qty, unit_cost=unit, extended_cost=ext,
            currency=text(r, "currency").upper(), supplier=text(r, "supplier"), supplier_vat=text(r, "supplier_vat"),
            manufacturer=text(r, "manufacturer"), origin=text(r, "origin"), category=text(r, "category"),
            supplier_country=text(r, "supplier_country"),
        ))
        if len(lines) >= MAX_ROWS:
            warnings.append(f"Stopped at {MAX_ROWS} lines.")
            break

    if not lines:
        raise BomError("No line with a cost was found under the header row.")
    currencies = {l.currency for l in lines if l.currency}
    if len(currencies) > 1:
        warnings.append(f"Several currencies found ({', '.join(sorted(currencies))}). Content Check v0.1 assumes "
                        "one currency: convert to EUR before uploading or the percentages will be wrong.")
    for fld in ("supplier", "origin", "manufacturer"):
        if fld not in mapping:
            warnings.append(f"No {fld} column found.")
    return ParsedBom(lines, {k: headers[v] for k, v in mapping.items()}, warnings, sheet)
