"""List of Italian tax codes to export from AIDA (company accounts), most defence-relevant first.

    python pipelines/registry/aida_request.py

Writes data/terminal/aida_tax_codes.txt (one code per line, to paste into AIDA's list search) and
data/terminal/aida_request.csv (the same list with names, for checking what came back).
"""
import csv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "terminal"
MILITARY = {"weapons_ammunition", "military_vehicles", "naval", "aerospace", "military_electronics", "mro_military"}


def main() -> int:
    with open(ROOT / "data" / "registry" / "suppliers_PUBLIC.csv", newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r["country"] == "IT" and r["tax_code"]]
    rows.sort(key=lambda r: (not set(r["segments"].split(";")) & MILITARY, not r["categories"],
                             r["role"] == "distributor", -int(r["awards"] or 0)))
    seen, out = set(), []
    for r in rows:
        if r["tax_code"] not in seen:
            seen.add(r["tax_code"])
            out.append(r)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "aida_request.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["rank", "codice_fiscale", "ragione_sociale", "segments", "categories", "awards"])
        for i, r in enumerate(out, 1):
            w.writerow([i, r["tax_code"], r["name"], r["segments"], r["categories"], r["awards"]])
    (OUT / "aida_tax_codes.txt").write_text("\n".join(r["tax_code"] for r in out) + "\n")
    print(f"{len(out)} tax codes -> {(OUT / 'aida_tax_codes.txt').relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
