"""Command line: audit a file without the web app, or start the web app.

  arsenale-check bom.xlsx --product "GCS block 2" --report out.xlsx
  arsenale-check serve --port 8000
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .content_check import BomError, build_plan, parse_bom, run_audit
from .content_check.report import build_report
from .registry import load_registry
from .rules import load_rules


def audit_file(args: argparse.Namespace) -> int:
    rules = load_rules(args.rules)
    registry = load_registry(args.suppliers, args.categories)
    path = Path(args.bom)
    try:
        bom = parse_bom(path.read_bytes(), path.name)
    except BomError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    audit = run_audit(bom, registry, rules, product=args.product or path.stem,
                      agreements_on=frozenset(a.upper() for a in args.agreement))
    plan = build_plan(audit, registry, rules, margin=args.margin / 100)
    d = audit.to_dict()
    sh = d["shares"]
    print(f"{audit.product}: {audit.status.upper()}  {audit.status_reason}")
    print(f"  confirmed {sh['confirmed']:.1%}  likely {sh['likely']:.1%}  best case {sh['best_case']:.1%}"
          f"  threshold {audit.threshold:.0%}")
    for s in plan.steps:
        print(f"  swap row {s.row} {s.label} -> {s.substitute}  +EUR {s.added_cost:,.0f}, {s.requal_months:.0f} mo,"
              f" confirmed {s.confirmed_share_after:.1%}")
    for l in audit.lines:
        if l.question:
            print(f"  ? row {l.row} {l.label}: {l.question}")
    if args.report:
        Path(args.report).write_bytes(build_report(d, plan.to_dict()))
        print(f"report written to {args.report}")
    return {"pass": 0, "at_risk": 1, "fail": 3}[audit.status]


def serve(args: argparse.Namespace) -> int:
    import uvicorn
    uvicorn.run("arsenale.web.app:create_app", factory=True, host=args.host, port=args.port, reload=args.reload)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "serve":
        sp = argparse.ArgumentParser(prog="arsenale-check serve")
        sp.add_argument("--host", default="127.0.0.1")
        sp.add_argument("--port", type=int, default=8000)
        sp.add_argument("--reload", action="store_true")
        return serve(sp.parse_args(argv[1:]))
    ap = argparse.ArgumentParser(prog="arsenale-check", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bom", help="bill of materials, .xlsx or .csv")
    ap.add_argument("--product", default="")
    ap.add_argument("--report", help="write the Excel report here")
    ap.add_argument("--agreement", action="append", default=[], help="count this agreement country as eligible (e.g. CA)")
    ap.add_argument("--margin", type=float, default=3.0, help="safety margin above the threshold, in points")
    ap.add_argument("--rules", help="rules TOML (default rules/safe.toml)")
    ap.add_argument("--suppliers", help="supplier registry CSV (default data/suppliers_SAMPLE.csv)")
    ap.add_argument("--categories", help="categories CSV (default data/categories.csv)")
    return audit_file(ap.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
