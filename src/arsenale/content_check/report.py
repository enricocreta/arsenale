"""Excel report: what goes to the client, and the sheet of questions to send back to them."""
from __future__ import annotations

import io
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .engine import ORIGIN_LABELS

INK, BLUE, PAPER = "18212B", "22405A", "F3F4F1"
STATUS_TEXT = {"pass": "PASSES", "at_risk": "AT RISK", "fail": "FAILS"}
STATUS_FILL = {"pass": "3F7D4E", "at_risk": "A86B14", "fail": "B23A3A"}


def _header(ws, row: int, values: list[str]) -> None:
    for i, v in enumerate(values, start=1):
        c = ws.cell(row=row, column=i, value=v)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=BLUE)
        c.alignment = Alignment(vertical="center", wrap_text=True)


def _widths(ws, widths: list[int]) -> None:
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w


def build_report(result: dict, plan: dict, audit_id: str = "") -> bytes:
    wb = Workbook()
    t = result["totals"]
    sh = result["shares"]

    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = "Arsenale Content Check"
    ws["A1"].font = Font(bold=True, size=16, color=BLUE)
    rows = [
        ("Product", result["product"]),
        ("Date", date.today().isoformat()),
        ("Audit id", audit_id),
        ("Rule", f"{result['rules_name']} (rules version {result['rules_version']})"),
        ("Threshold", result["threshold"]),
        ("Agreements counted as eligible", ", ".join(result["agreements_on"]) or "none"),
        ("Result", STATUS_TEXT[result["status"]]),
        ("Why", result["status_reason"]),
        ("Total component cost", t["total"]),
        ("Confirmed European content", sh["confirmed"]),
        ("Likely European content", sh["likely"]),
        ("Best case (all unknown origins European)", sh["best_case"]),
        ("Eligible value still missing (confirmed basis)", result["gap_to_threshold"]),
        ("Plan target", plan["target"]),
        ("Plan reaches target", "yes" if plan["reaches_threshold"] else "no"),
        ("Plan added cost", plan["added_cost"]),
        ("Plan longest requalification (months)", plan["longest_requal_months"]),
        ("Supplier registry", result["registry_source"]),
    ]
    for i, (k, v) in enumerate(rows, start=3):
        ws.cell(row=i, column=1, value=k).font = Font(bold=True)
        c = ws.cell(row=i, column=2, value=v)
        if k in ("Threshold", "Plan target") or k.endswith("content") or k.startswith("Best case"):
            c.number_format = "0.0%"
        elif isinstance(v, float):
            c.number_format = "#,##0"
        if k == "Result":
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=STATUS_FILL[result["status"]])
    n = len(rows) + 4
    for line in [
        "Arsenale computes the shares from the bill of materials, the declared origins and its supplier registry.",
        "Whether a component originates in a country, and whether an agreement covers a third country, are legal "
        "determinations: counsel signs them off before this report is relied on.",
        "",
        "Origin calls reviewed by (counsel): ______________________   Date: ____________",
    ]:
        ws.cell(row=n, column=1, value=line).alignment = Alignment(wrap_text=False)
        n += 1
    _widths(ws, [48, 70])

    ls = wb.create_sheet("Bill of materials")
    _header(ls, 1, ["Row", "Part number", "Component", "Category", "Value", "Supplier", "Manufacturer", "Origin",
                    "Class", "Origin source", "Confidence", "Note", "Question for the client"])
    for i, l in enumerate(result["lines"], start=2):
        vals = [l["row"], l["part_number"], l["label"], l["category_label"], l["value"], l["supplier"],
                l["manufacturer"], l["country"] or "?", ORIGIN_LABELS[l["origin_class"]], l["origin_source"],
                l["confidence"], l["note"], l["question"]]
        for j, v in enumerate(vals, start=1):
            c = ls.cell(row=i, column=j, value=v)
            if j == 5:
                c.number_format = "#,##0.00"
    _widths(ls, [6, 14, 30, 22, 12, 30, 28, 8, 16, 20, 11, 60, 60])
    ls.freeze_panes = "A2"

    ps = wb.create_sheet("Plan")
    _header(ps, 1, ["Step", "Row", "Component", "Switch to", "Added cost", "Requalification (months)",
                    "Confirmed share after"])
    for i, s in enumerate(plan["steps"], start=2):
        for j, v in enumerate([i - 1, s["row"], s["label"], s["substitute"], s["added_cost"], s["requal_months"],
                               s["confirmed_share_after"]], start=1):
            c = ps.cell(row=i, column=j, value=v)
            if j == 7:
                c.number_format = "0.0%"
            elif j == 5:
                c.number_format = "#,##0"
    _widths(ps, [6, 6, 44, 40, 12, 22, 20])

    cs = wb.create_sheet("All candidates")
    _header(cs, 1, ["Row", "Component", "Value", "Class", "Origin", "Score (EUR per month of pain)",
                    "Substitute 1", "Substitute 2", "Substitute 3"])
    for i, c in enumerate(plan["candidates"], start=2):
        subs = [f"{s['name']} ({s['country']}, {s['requal_months']:.0f} mo, +{s['premium_pct'] * 100:.0f}%)"
                for s in c["substitutes"]] or ["No eligible substitute in the registry"]
        for j, v in enumerate([c["row"], c["label"], c["value"], ORIGIN_LABELS[c["origin_class"]],
                               c["country"] or "?", round(c["score"])] + subs, start=1):
            cs.cell(row=i, column=j, value=v)
    _widths(cs, [6, 34, 12, 16, 8, 26, 44, 44, 44])

    qs = wb.create_sheet("Questions for the client")
    _header(qs, 1, ["Row in your file", "Part number", "Component", "Supplier", "Question", "Your answer"])
    rown = 2
    for l in result["lines"]:
        if l["question"]:
            for j, v in enumerate([l["row"], l["part_number"], l["label"], l["supplier"], l["question"], ""], start=1):
                qs.cell(row=rown, column=j, value=v)
            rown += 1
    _widths(qs, [14, 14, 30, 30, 70, 40])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
