"""Defence contract winners from TED (Tenders Electronic Daily).

Pulls every contract award notice that is either under the defence procurement directive (2009/81/EC)
or classified under CPV division 35 (security, fire-fighting, police and defence equipment), then
aggregates the winners into one row per company.

Structured winner fields exist only for eForms notices (from late 2023), so that is the window.

    python pipelines/registry/ted_winners.py            # fetch (cached) and aggregate
    python pipelines/registry/ted_winners.py --refresh  # re-download

Output: data/registry/ted_winners.csv. Raw notices are cached in data/raw/ted/ (not committed).
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "ted"
OUT = ROOT / "data" / "registry" / "ted_winners.csv"
API = "https://api.ted.europa.eu/v3/notices/search"

QUERIES = {
    "defence_directive": "legal-basis=32009L0081 AND winner-name=*",
    "cpv35": "classification-cpv=35* AND winner-name=*",  # narrowed to MILITARY_CPV when aggregating
}
FIELDS = ["publication-number", "publication-date", "notice-type", "legal-basis", "classification-cpv",
          "organisation-country-buyer", "winner-name", "winner-country", "winner-identifier", "winner-size",
          "winner-owner-nationality", "winner-city", "organisation-country-subcontractor",
          "result-value-notice", "result-value-cur-notice", "organisation-name-buyer"]

ISO3 = {"AUT": "AT", "BEL": "BE", "BGR": "BG", "HRV": "HR", "CYP": "CY", "CZE": "CZ", "DNK": "DK", "EST": "EE",
        "FIN": "FI", "FRA": "FR", "DEU": "DE", "GRC": "GR", "HUN": "HU", "IRL": "IE", "ITA": "IT", "LVA": "LV",
        "LTU": "LT", "LUX": "LU", "MLT": "MT", "NLD": "NL", "POL": "PL", "PRT": "PT", "ROU": "RO", "SVK": "SK",
        "SVN": "SI", "ESP": "ES", "SWE": "SE", "ISL": "IS", "LIE": "LI", "NOR": "NO", "CHE": "CH", "GBR": "GB",
        "UKR": "UA", "USA": "US", "CAN": "CA", "ISR": "IL", "TUR": "TR", "KOR": "KR", "JPN": "JP", "AUS": "AU",
        "CHN": "CN", "RUS": "RU", "BLR": "BY", "IRN": "IR", "PRK": "KP", "IND": "IN", "SGP": "SG", "ZAF": "ZA",
        "BRA": "BR", "ARE": "AE", "SAU": "SA", "SRB": "RS", "MKD": "MK", "ALB": "AL", "MNE": "ME", "BIH": "BA",
        "MDA": "MD", "GEO": "GE", "TWN": "TW", "NZL": "NZ", "MEX": "MX", "ARG": "AR", "CHL": "CL", "MYS": "MY",
        "THA": "TH", "VNM": "VN", "PAK": "PK", "EGY": "EG", "MAR": "MA", "TUN": "TN", "HKG": "HK"}

# CPV 35 also covers police, fire-fighting and medical safety gear. Under the general directive only the
# military groups count: weapons and ammunition, military vehicles, warships, military aircraft and
# spacecraft, military electronic systems.
MILITARY_CPV = ("353", "354", "355", "356", "357")

# CPV prefixes for goods and work that sit in a defence supply chain (as opposed to food, fuel, medical,
# clothing, cleaning, consultancy, meal vouchers). Division 30 only for computers (302): 301 is office
# machinery and supplies, and 30199770 is luncheon vouchers.
# A firm counts as industrial when at least INDUSTRIAL_SHARE of its awards carry one of these codes.
INDUSTRIAL_CPV = ("353", "354", "355", "356", "357", "302", "31", "32", "341", "342", "343", "344", "345", "347",
                  "348", "38", "42", "43", "441", "443", "444", "445", "446", "448", "48", "5021", "5022",
                  "5024", "5031", "5032", "5033", "5034", "5041", "5042", "5053", "5084", "73", "24613", "2461",
                  "3496", "3497", "3471", "3473", "3474", "3521", "35125")

INDUSTRIAL_SHARE = 1 / 3


def is_industrial(cpvs) -> bool:
    return any(str(c).startswith(INDUSTRIAL_CPV) for c in cpvs)


# EU VAT prefixes that differ from ISO codes
VAT_PREFIX = {"GR": "EL"}


def post(body: dict, tries: int = 4) -> dict:
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    for i in range(tries):
        try:
            return json.load(urllib.request.urlopen(req, timeout=120))
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tries - 1:
                raise
            print(f"  retry after {e}", file=sys.stderr)
            time.sleep(5 * (i + 1))
    raise RuntimeError("unreachable")


def fetch(name: str, query: str, refresh: bool) -> Path:
    path = RAW / f"{name}.jsonl"
    if path.exists() and not refresh:
        return path
    RAW.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    body = {"query": query, "fields": FIELDS, "limit": 250, "paginationMode": "ITERATION"}
    n = 0
    with open(tmp, "w", encoding="utf-8") as fh:
        while True:
            d = post(body)
            for notice in d.get("notices", []):
                notice.pop("links", None)
                fh.write(json.dumps(notice, ensure_ascii=False) + "\n")
                n += 1
            token = d.get("iterationNextToken")
            print(f"  {name}: {n} / {d.get('totalNoticeCount')}", file=sys.stderr)
            if not token or not d.get("notices"):
                break
            body["iterationNextToken"] = token
            time.sleep(0.3)
    tmp.rename(path)
    return path


# ---------------------------------------------------------------- winners
def first_lang(v) -> list[str]:
    if isinstance(v, dict):
        for lang in ("eng", "ita", "deu", "fra"):
            if lang in v:
                return v[lang]
        return next(iter(v.values()), [])
    return v or []


def parse_vat(identifier: str, country: str | None) -> str | None:
    """Only return identifiers that look like EU VAT numbers for the winner's own country."""
    s = re.sub(r"^(vat|ust-?id|p\.?\s?iva|tva|nip|cif|nif)[\s:.\-]*", "", identifier.strip(), flags=re.I)
    s = re.sub(r"[^0-9A-Za-z]", "", s).upper()
    if not country:
        return None
    prefix = VAT_PREFIX.get(country, country)
    if s.startswith(prefix) and 8 <= len(s) - 2 <= 12 and s[2:3].isdigit():
        return s
    if country == "IT" and s.isdigit() and len(s) == 11:
        return "IT" + s
    return None


def winners_of(notice: dict) -> list[dict]:
    """Align the parallel winner lists of a notice. Falls back conservatively when they don't line up."""
    names = first_lang(notice.get("winner-name"))
    countries = [ISO3.get(c, c[:2]) for c in notice.get("winner-country", [])]
    ids = notice.get("winner-identifier", [])
    sizes = notice.get("winner-size", [])
    owners = notice.get("winner-owner-nationality", [])
    out = []
    for i, name in enumerate(names):
        if len(countries) == len(names):
            c = countries[i]
        elif len(set(countries)) == 1:
            c = countries[0]
        else:
            continue  # can't tell which country belongs to which winner
        ident = ids[i] if len(ids) == len(names) else (ids[0] if len(names) == 1 and ids else "")
        out.append({
            "name": name.strip(), "country": c, "identifier": ident,
            "vat": parse_vat(ident, c) if ident else None,
            "size": sizes[i] if len(sizes) == len(names) else (sizes[0] if len(names) == 1 and sizes else ""),
            "owner": (ISO3.get(owners[0], "") if len(names) == 1 and len(owners) == 1 else ""),
        })
    return out


def norm_key(name: str) -> str:
    from arsenale.registry import norm_name  # noqa: PLC0415  (keeps the script runnable without install)
    return norm_name(name)


def aggregate(paths: list[Path]) -> list[dict]:
    seen: set[str] = set()
    firms: dict[tuple, dict] = {}
    cpvs: dict[tuple, Counter] = defaultdict(Counter)
    for path in paths:
        for line in open(path, encoding="utf-8"):
            n = json.loads(line)
            pub = n["publication-number"]
            if pub in seen:
                continue
            seen.add(pub)
            day = (n.get("publication-date") or "")[:10]
            directive = "32009L0081" in (n.get("legal-basis") or [])
            notice_cpvs = sorted(set(n.get("classification-cpv") or []))
            if not directive and not any(c.startswith(MILITARY_CPV) for c in notice_cpvs):
                continue
            keys_done: set[tuple] = set()
            for w in winners_of(n):
                if not w["name"] or not w["country"]:
                    continue
                key = (w["vat"],) if w["vat"] else (norm_key(w["name"]), w["country"])
                if key in keys_done:
                    continue
                keys_done.add(key)
                f = firms.setdefault(key, {
                    "name": w["name"], "country": w["country"], "vat": w["vat"] or "", "national_ids": set(),
                    "sizes": Counter(), "owners": Counter(), "awards": 0, "defence_directive_awards": 0,
                    "buyers": Counter(), "first": day, "last": day, "notices": [],
                })
                f["awards"] += 1
                f["industrial_awards"] = f.get("industrial_awards", 0) + is_industrial(notice_cpvs)
                f["defence_directive_awards"] += directive
                if w["identifier"] and not w["vat"]:
                    f["national_ids"].add(w["identifier"].strip())
                if w["size"]:
                    f["sizes"][w["size"]] += 1
                if w["owner"]:
                    f["owners"][w["owner"]] += 1
                for b in set(n.get("organisation-country-buyer") or []):
                    f["buyers"][ISO3.get(b, b[:2])] += 1
                f["first"], f["last"] = min(f["first"], day), max(f["last"], day)
                if len(f["notices"]) < 5:
                    f["notices"].append(pub)
                for c in notice_cpvs:
                    cpvs[key][c[:5]] += 1
    rows = []
    for key, f in firms.items():
        rows.append({
            "name": f["name"], "country": f["country"], "vat": f["vat"],
            "national_ids": ";".join(sorted(f["national_ids"]))[:120],
            "size": f["sizes"].most_common(1)[0][0] if f["sizes"] else "",
            "owner_nationality": f["owners"].most_common(1)[0][0] if f["owners"] else "",
            "industrial": int(f.get("industrial_awards", 0) >= INDUSTRIAL_SHARE * f["awards"]),
            "industrial_awards": f.get("industrial_awards", 0),
            "awards": f["awards"], "defence_directive_awards": f["defence_directive_awards"],
            "buyer_countries": ";".join(c for c, _ in f["buyers"].most_common(5)),
            "cpv5": ";".join(c for c, _ in cpvs[key].most_common(8)),
            "first_award": f["first"], "last_award": f["last"],
            "ted_notices": ";".join(f["notices"]),
        })
    rows.sort(key=lambda r: (-r["industrial"], -r["awards"], r["name"]))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    paths = [fetch(name, q, args.refresh) for name, q in QUERIES.items()]
    rows = aggregate(paths)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} firms -> {OUT.relative_to(ROOT)}  (retrieved {date.today()})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
