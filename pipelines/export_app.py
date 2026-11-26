"""Export the terminal's data for the desktop app (app/index.html): JSON files the page loads.

    python pipelines/export_app.py                      # writes app/data/*.json
    python pipelines/export_app.py --as-of 2026-11-26

The page has no Python behind it, so every figure it shows is computed here, by the same code the
web terminal uses: capacity status, the investor screen, tender fits and similar firms.

Files (each a JSON array, one record per line, so a diff stays readable):
- firms.json    one record per firm: identity, segments, owner, capacity, investor summary
- details.json  per firm: last awards, open tenders it fits, similar firms
- tenders.json  open tenders with their best-fitting suppliers
- meta.json     as-of date, labels, counts

The data includes figures from filed accounts (AIDA, Bureau van Dijk). AIDA is licensed: keep the app
private, or drop those fields, before sharing it outside the licence.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from arsenale.rules import load_rules  # noqa: E402
from arsenale.terminal.data import SEGMENT_LABELS, Terminal  # noqa: E402
from arsenale.terminal.invest import NEED_LABELS, OWNER_LABELS, SIZE_LABELS  # noqa: E402

OUT = ROOT / "app" / "data"


def r(v, n=3):
    return round(v, n) if isinstance(v, float) else v


def lines(path: Path, rows: list) -> None:
    """A JSON array with one record per line."""
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("[\n" + ",\n".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) for x in rows) + "\n]\n")


def firm_record(t: Terminal, f, el) -> dict:
    c = f.capacity
    rec = {"id": f.id, "n": f.name, "c": f.country, "r": f.role, "s": list(f.segments), "src": list(f.sources),
           "aw": f.awards, "la": f.last_award, "sp": f.defence_specialist, "cc": f.control_country or "",
           "par": f.parent_name, "st": c.status if c else "unknown", "cpv": list(f.cpv[:6])}
    if c and c.saturation is not None:
        rec["sat"] = r(c.saturation, 2)
        rec["fl"] = c.is_floor
    if f.signals.revenue_eur and f.role != "distributor":
        p = t.investor(f, el)
        fin, m, n = p["fin"], p["mom"], p["need"]
        rec["inv"] = {"ok": p["owner_kind"], "own": p["owner"], "occ": p["owner_cc"], "fit": p["fit"], "sz": p["size"],
                      "rev": r(fin["revenue"], 0), "yr": fin["year"], "g": r(fin["growth"]), "mg": r(fin["margin"]),
                      "lev": r(fin["leverage"], 2), "hc": fin["headcount"], "cx": r(fin["capex_ratio"]),
                      "prov": fin["province"], "desc": fin["description"][:400],
                      "a12": m.get("n_12m"), "ap": m.get("n_prev"), "v12": r(m.get("value_12m"), 0),
                      "btb": r(p["book_to_bill"], 2), "need": n.level, "ns": n.score, "ne": n.evidence,
                      "why": [[w, s] for w, s in n.reasons], "risk": p["risks"]}
    return rec


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    el = load_rules().eligible
    t = Terminal(as_of=a.as_of)
    a.out.mkdir(parents=True, exist_ok=True)

    firms = [firm_record(t, f, el) for f in t.firms]
    lines(a.out / "firms.json", firms)

    details = []
    for f in t.firms:
        aw = sorted(t.awards_of(f.id), key=lambda x: x.date, reverse=True)[:12]
        details.append({
            "id": f.id,
            "awards": [[x.date, x.source, r(x.value_eur, 0), x.cpv, x.buyer[:90], x.buyer_country] for x in aw],
            "tenders": [[x.ref, r(s, 2)] for x, s, _ in t.tenders_for(f, el)[:10]],
            "alts": [[g.id, r(s, 2)] for g, s in t.alternatives(f, el, n=6)],
        })
    lines(a.out / "details.json", details)

    tenders = []
    for x in t.tenders:
        b = t.bidders(x, el)
        tenders.append({"ref": x.ref, "dl": x.deadline.isoformat(), "k": x.deadline_kind, "t": x.title[:300],
                        "su": x.subject, "b": x.buyer, "bc": x.buyer_country, "cpv": list(x.cpv[:12]),
                        "dd": x.defence_directive, "pr": x.procedure_label, "v": r(x.value, 0), "cur": x.currency,
                        "noise": x.noise(t.as_of), "nb": len(b),
                        "bid": [[f.id, r(s, 2), tr] for f, s, _, tr in b[:40]]})
    lines(a.out / "tenders.json", tenders)

    meta = {"as_of": t.as_of.isoformat(), "n_firms": len(firms), "n_tenders": len(tenders),
            "segments": SEGMENT_LABELS, "owners": OWNER_LABELS, "needs": NEED_LABELS, "sizes": SIZE_LABELS,
            "eligible": sorted(el)}
    (a.out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    for p in sorted(a.out.glob("*.json")):
        print(f"{p.name}: {p.stat().st_size / 1e6:.1f} MB", file=sys.stderr)


if __name__ == "__main__":
    main()
