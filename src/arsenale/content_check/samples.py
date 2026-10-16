"""The fictional sample bill of materials and the blank upload template, built on demand."""
from __future__ import annotations

import io

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

HEADERS = ["Part number", "Description", "Category", "Quantity", "Unit cost (EUR)", "Supplier", "Supplier VAT",
           "Manufacturer", "Country of origin"]

# A UAV ground control station. Every company is fictional.
SAMPLE_ROWS = [
    ["GCS-100", "Rugged laptop", "computing", 1, 9000, "Tech Rugged Distribution GmbH", "", "Rhein Rugged Computing GmbH", ""],
    ["GCS-110", "Datalink radio", "radio_datalink", 2, 7000, "Atlantic Tactical Radio Inc", "", "", ""],
    ["GCS-120", "Antenna mast", "masts_antennas", 1, 3500, "Officine Rossi Srl", "", "", ""],
    ["GCS-130", "Machined chassis", "machined_parts", 1, 6000, "Meccanica Valtrompia Srl", "", "", ""],
    ["GCS-140", "Power supply unit", "power_electronics", 2, 1100, "Shenzhen Power OEM Co", "", "", ""],
    ["GCS-150", "Cable harness", "harness", 1, 1800, "Cablaggi Emiliani Srl", "", "", ""],
    ["GCS-160", "Rugged display", "displays", 2, 2000, "Bayern Displays GmbH", "", "", ""],
    ["GCS-170", "Joystick controller", "hmi_controls", 1, 1500, "Midlands Control Systems Ltd", "", "", ""],
    ["GCS-180", "Mission planning software licence", "software", 1, 7000, "Logiciel Defense SAS", "", "", ""],
    ["GCS-190", "GNSS receiver", "gnss", 1, 3000, "Pacific Positioning Corp", "", "", ""],
    ["GCS-200", "Battery pack", "batteries", 2, 1250, "Akumulatory PL Sp. z o.o.", "", "", ""],
    ["GCS-210", "Connector kit", "connectors", 1, 1200, "Elettro Distribuzione Srl", "", "", ""],
]


def _book(rows: list[list]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "BOM"
    ws.append(HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="22405A")
    for r in rows:
        ws.append(r)
    for col, w in zip("ABCDEFGHI", (12, 34, 18, 10, 16, 32, 16, 30, 18)):
        ws.column_dimensions[col].width = w
    notes = wb.create_sheet("How to fill")
    for line in [
        "One row per component of the end product.",
        "Required: a description or part number, and a cost (unit cost, or a line total).",
        "Quantity defaults to 1. Use one currency for the whole file (EUR).",
        "Country of origin: where the part is manufactured (last substantial transformation), not where you buy it.",
        "Bought through a distributor? Put the distributor in Supplier and the real maker in Manufacturer.",
        "Category helps find substitutes: computing, displays, radio_datalink, gnss, power_electronics, batteries,",
        "motors, connectors, harness, pcb, hmi_controls, optics, machined_parts, composites, software, masts_antennas.",
    ]:
        notes.append([line])
    notes.column_dimensions["A"].width = 110
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def sample_bom() -> bytes:
    return _book(SAMPLE_ROWS)


def template_bom() -> bytes:
    return _book([])
