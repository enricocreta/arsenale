"""Enrich the registry: VIES for VAT numbers, GLEIF for legal identity and ultimate parent.

- VIES (EU VAT system) says whether a VAT number is valid and returns the registered name. An invalid
  number is dropped from the VAT column so it can't produce a "high confidence" match.
- GLEIF (Legal Entity Identifiers) finds the firm by name and country and returns its ultimate parent.
  A parent outside the EU/EEA matters: SAFE also looks at who controls the contractor.

Cached and resumable: results go to data/registry/enrichment.csv and already-checked firms are skipped.
GLEIF allows 60 requests a minute, so this is slow; --limit takes the most-awarded firms first.

    python pipelines/registry/enrich.py --limit 500
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "data" / "registry"
CACHE = REG / "enrichment.csv"
sys.path.insert(0, str(ROOT / "src"))
from arsenale.registry import norm_name  # noqa: E402
from rapidfuzz import fuzz  # noqa: E402

FIELDS = ["key", "vat_checked", "vat_valid", "vies_name", "lei", "lei_name", "lei_score", "parent_lei",
          "parent_name", "parent_country", "parent_exception", "checked"]
VAT_PREFIX = {"GR": "EL"}
_last = [0.0]


def get(url: str, min_gap: float = 1.05) -> dict | None:
    wait = _last[0] + min_gap - time.time()
    if wait > 0:
        time.sleep(wait)
    for attempt in range(3):
        _last[0] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}),
                                        timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                time.sleep(30)
                continue
            if attempt == 2:
                return None
        except (urllib.error.URLError, TimeoutError):
            time.sleep(5)
    return None


def vies(vat: str) -> tuple[bool | None, str]:
    cc, num = vat[:2], vat[2:]
    d = get(f"https://ec.europa.eu/taxation_customs/vies/rest-api/ms/{VAT_PREFIX.get(cc, cc)}/vat/{num}", 0.3)
    if not d or d.get("userError") not in ("VALID", "INVALID", None):
        return None, ""  # service down for that member state: unknown, retry another day
    name = (d.get("name") or "").strip()
    return bool(d.get("isValid")), "" if name in ("---", "") else re.sub(r"\s+", " ", name)


def gleif(name: str, country: str) -> dict:
    q = urllib.parse.urlencode({"filter[fulltext]": name, "page[size]": 10})
    d = get(f"https://api.gleif.org/api/v1/lei-records?{q}")
    best, score = None, 0.0
    for r in (d or {}).get("data", []):
        e = r["attributes"]["entity"]
        if e["legalAddress"]["country"] != country:
            continue
        names = [e["legalName"]["name"]] + [o["name"] for o in e.get("otherNames") or []]
        s = max(fuzz.token_sort_ratio(norm_name(n), norm_name(name)) for n in names)
        if s > score:
            best, score = r, s
    if not best or score < 90:
        return {}
    out = {"lei": best["id"], "lei_name": best["attributes"]["entity"]["legalName"]["name"], "lei_score": round(score)}
    return out | parent(best["id"])


def parent(lei: str) -> dict:
    """Ultimate parent, else direct parent, else the reason given for not reporting one."""
    for rel in ("ultimate-parent", "direct-parent"):
        p = get(f"https://api.gleif.org/api/v1/lei-records/{lei}/{rel}")
        if p and p.get("data"):
            pe = p["data"]["attributes"]["entity"]
            return {"parent_lei": p["data"]["id"], "parent_name": pe["legalName"]["name"],
                    "parent_country": pe["legalAddress"]["country"]}
    x = get(f"https://api.gleif.org/api/v1/lei-records/{lei}/ultimate-parent-reporting-exception")
    reason = ((x or {}).get("data") or {}).get("attributes", {}).get("reason") or ""
    return {"parent_exception": reason}   # NATURAL_PERSONS, NON_CONSOLIDATING, NON_PUBLIC, NO_KNOWN_PERSON


def recheck() -> int:
    with open(CACHE, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    n = 0
    for r in rows:
        if r.get("lei") and not r.get("parent_name") and not r.get("parent_exception"):
            r |= parent(r["lei"])
            n += 1
    with open(CACHE, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"rechecked {n} parents -> {CACHE.relative_to(ROOT)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=300)
    ap.add_argument("--no-gleif", action="store_true")
    ap.add_argument("--recheck-parents", action="store_true",
                    help="re-query parents for firms that have an LEI but no parent on file")
    args = ap.parse_args()
    if args.recheck_parents:
        return recheck()
    with open(REG / "suppliers_PUBLIC.csv", newline="", encoding="utf-8") as fh:
        firms = list(csv.DictReader(fh))
    done = {}
    if CACHE.exists():
        with open(CACHE, newline="", encoding="utf-8") as fh:
            done = {r["key"]: r for r in csv.DictReader(fh)}
    # firms with a component category first, then by awards
    todo = [f for f in firms if f["key"] not in done]
    todo.sort(key=lambda f: (not f["categories"], -int(f["awards"] or 0)))
    todo = todo[: args.limit]
    new = not CACHE.exists()
    with open(CACHE, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        for i, f in enumerate(todo, 1):
            row = {"key": f["key"], "checked": str(date.today())}
            if f["vat"]:
                valid, vname = vies(f["vat"])
                row |= {"vat_checked": f["vat"], "vat_valid": "" if valid is None else int(valid), "vies_name": vname}
            if not args.no_gleif:
                row |= gleif(f["name"], f["country"])
            w.writerow(row)
            fh.flush()
            if i % 25 == 0:
                print(f"  {i}/{len(todo)}", file=sys.stderr)
    print(f"enriched {len(todo)} firms -> {CACHE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
