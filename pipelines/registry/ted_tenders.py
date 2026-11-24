"""Open defence tenders from TED: calls for competition whose deadline has not passed yet.

Same scope as ted_winners.py (defence directive 2009/81/EC, or military CPV groups 353-357), but contract
*notices* instead of award notices: what buyers are about to buy, not what they bought.

    python pipelines/registry/ted_tenders.py              # fetch and write data/terminal/tenders.csv
    python pipelines/registry/ted_tenders.py --as-of 2026-11-24

Restricted procedures only publish a deadline for requests to participate; the tender deadline comes
later in the invitation. Both are kept, and the terminal shows which one it is.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ted_winners import ISO3, MILITARY_CPV, post  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "terminal" / "tenders.csv"
FIELDS = ["publication-number", "publication-date", "notice-type", "legal-basis", "procedure-type", "notice-title",
          "title-proc", "classification-cpv", "buyer-name", "buyer-country", "deadline-receipt-tender-date-lot",
          "deadline-receipt-request-date-lot", "estimated-value-proc", "estimated-value-cur-proc",
          "estimated-value-lot", "estimated-value-cur-lot"]
COLUMNS = ["ref", "published", "deadline", "deadline_kind", "title", "subject", "buyer", "buyer_country", "cpv",
           "legal_basis", "procedure", "value", "currency"]


def query(as_of: date) -> str:
    d = as_of.strftime("%Y%m%d")
    mil = " ".join(f"{p}*" for p in MILITARY_CPV)
    return (f"(legal-basis=32009L0081 OR classification-cpv IN ({mil})) AND notice-type IN (cn-standard cn-desg) "
            f"AND (deadline-receipt-tender-date-lot>={d} OR deadline-receipt-request-date-lot>={d})")


def fetch(as_of: date) -> list[dict]:
    body = {"query": query(as_of), "fields": FIELDS, "limit": 250, "paginationMode": "ITERATION"}
    out: list[dict] = []
    while True:
        d = post(body)
        out.extend(d.get("notices", []))
        print(f"  open notices: {len(out)} / {d.get('totalNoticeCount')}", file=sys.stderr)
        token = d.get("iterationNextToken")
        if not token or not d.get("notices"):
            return out
        body["iterationNextToken"] = token
        time.sleep(0.3)


# ---------------------------------------------------------------- parsing
def text(v, prefer=("eng", "ita", "fra", "deu", "spa")) -> str:
    """A multilingual TED field as one string: English first, else the first language present."""
    if isinstance(v, dict):
        for lang in prefer:
            if lang in v:
                v = v[lang]
                break
        else:
            v = next(iter(v.values()), "")
    if isinstance(v, list):
        v = v[0] if v else ""
    return re.sub(r"\s+", " ", str(v or "")).strip()


def subject(notice_title: str) -> str:
    """TED's English notice title reads 'Country – CPV label – original title': keep the CPV label."""
    parts = [p.strip() for p in notice_title.split(" – ")]
    return parts[1] if len(parts) >= 3 else ""


def first_future(dates, as_of: date) -> str:
    days = sorted({str(x)[:10] for x in (dates or []) if str(x)[:10] >= as_of.isoformat()})
    return days[0] if days else ""


def money(v) -> str:
    v = v[0] if isinstance(v, list) and v else v
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    return f"{x:.0f}" if x > 0 else ""


def row(n: dict, as_of: date) -> dict | None:
    tender = first_future(n.get("deadline-receipt-tender-date-lot"), as_of)
    request = first_future(n.get("deadline-receipt-request-date-lot"), as_of)
    if not (tender or request):
        return None
    cpv = list(dict.fromkeys(str(c) for c in n.get("classification-cpv") or []))
    value = money(n.get("estimated-value-proc")) or money(n.get("estimated-value-lot"))
    cur = text(n.get("estimated-value-cur-proc")) or text(n.get("estimated-value-cur-lot"))
    bc = n.get("buyer-country") or []
    return {
        "ref": n["publication-number"], "published": str(n.get("publication-date", ""))[:10],
        "deadline": request or tender, "deadline_kind": "requests" if request else "tenders",
        "title": text(n.get("title-proc"), prefer=()), "subject": subject(text(n.get("notice-title"), prefer=("eng",))),
        "buyer": text(n.get("buyer-name"), prefer=()), "buyer_country": ISO3.get(bc[0], bc[0]) if bc else "",
        "cpv": ";".join(cpv), "legal_basis": ";".join(dict.fromkeys(n.get("legal-basis") or [])),
        "procedure": n.get("procedure-type", ""), "value": value, "currency": cur if value else "",
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    rows = [r for r in (row(n, a.as_of) for n in fetch(a.as_of)) if r]
    rows.sort(key=lambda r: r["deadline"])
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} open tenders -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
