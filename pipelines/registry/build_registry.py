"""Merge the public sources into the supplier registry Content Check reads.

Inputs (whichever exist, all in data/registry/):
  ted_winners.csv     TED defence awards, EU-wide                        (ted_winners.py)
  anac_defence.csv    Italian defence awards from ANAC                  (anac_defence.py)
  enrichment.csv      VIES-checked names and GLEIF ultimate parents     (enrich.py)

Output: data/registry/suppliers_PUBLIC.csv in the registry schema, plus provenance columns.

Every firm gets role "unverified": a contract award shows a firm *sold* something, not that it *makes*
it. The engine therefore counts a match on these firms as a lead, not as a confirmed origin.
Categories come from the CPV codes of the awards; the mapping below is a heuristic.
"""
from __future__ import annotations

import csv
import hashlib
import html
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "data" / "registry"
sys.path.insert(0, str(ROOT / "src"))
from arsenale.registry import Registry, norm_name, norm_vat  # noqa: E402

INDUSTRIAL_SHARE = 1 / 3   # same cut as ted_winners.py

# Cities, provinces and regions buy pistols, ammunition and uniforms for their local police and game
# wardens under the same CPV codes as an army. Those sales are not defence demand, and the firms that make
# them (gun shops, tailors, shooting clubs) are not the defence supply base. A firm whose buyers are all
# local government, and that never won a defence award on TED, is left out. ANAC gives a firm's top
# three buyers, so a firm with a defence buyer further down its list is left out too: rare, and visible
# in the count this script prints.
LOCAL_BUYER = re.compile(r"\b(COMUNE|PROVINCIA|PROVINCIALE|CITTA'? METROPOLITANA|REGIONE|UNIONE DEI COMUNI|"
                         r"COMUNITA'? MONTANA|ROMA CAPITALE|MUNICIPIO|POLIZIA LOCALE|ENTE PARCO|PARCO NAZIONALE|"
                         r"PARCO REGIONALE|UNITA'? SANITARIA|AZIENDA SANITARIA|ASL)\b", re.I)
NATIONAL_FORCE = re.compile(r"CARABINIERI|ESERCITO|MARINA|AERONAUTICA|DIFESA|GUARDIA DI FINANZA|POLIZIA DI STATO|"
                            r"VIGILI DEL FUOCO|ARMAMENTI", re.I)
# A winner that is a public body or a club, not a company: a regiment, a command, a shooting-range section.
NOT_A_COMPANY = re.compile(r"\b(REGGIMENTO|COMANDO|BRIGATA|BATTAGLIONE|STORMO|MINISTERO|TIRO A SEGNO|T\.S\.N\.|"
                           r"ASSOCIAZIONE SPORTIVA|A\.S\.D\.|UNIVERSITA'?|POLITECNICO)(\W|$)", re.I)


def local_only(top_buyers: str | None) -> bool:
    """True when every listed buyer is a city, province or region, not a national force."""
    buyers = [b for b in (top_buyers or "").split(";") if b.strip()]
    return bool(buyers) and all(LOCAL_BUYER.search(b) and not NATIONAL_FORCE.search(b) for b in buyers)

# Longest prefix wins. Component categories match data/categories.csv.
CPV_CATEGORY = {
    "302": "computing", "30213": "computing", "30231": "displays",
    "322": "radio_datalink", "3225": "radio_datalink", "3240": "radio_datalink", "3241": "radio_datalink",
    "3242": "radio_datalink", "3252": "radio_datalink", "3257": "radio_datalink", "3571": "radio_datalink",
    "3811": "gnss",
    "386": "optics", "3865": "optics",
    "3115": "power_electronics", "3117": "power_electronics",
    "314": "batteries",
    "311": "motors",
    "3121": "connectors", "3122": "connectors",
    "313": "harness",
    "317": "pcb",
    "48": "software", "722": "software",
    "4453": "machined_parts", "4451": "machined_parts",
}
# What a firm works on at system level, for search and display.
CPV_SEGMENT = {
    "353": "weapons_ammunition", "2461": "weapons_ammunition", "354": "military_vehicles",
    "341": "vehicles", "342": "vehicles", "355": "naval", "345": "naval", "356": "aerospace", "347": "aerospace",
    "357": "military_electronics", "32": "electronics_telecom", "31": "electrical", "30": "computing",
    "38": "instruments_optics", "48": "software", "72": "it_services", "73": "research",
    "506": "mro_military", "502": "mro", "5084": "mro_military", "42": "machinery", "358": "soldier_equipment",
}


PLACEHOLDER = re.compile(r"inesistente|non definit|sconosciut|^n\.?d\.?$|^-+$", re.I)


def lookup(table: dict[str, str], code: str) -> str | None:
    for n in range(len(code), 1, -1):
        if code[:n] in table:
            return table[code[:n]]
    return None


def read(name: str) -> list[dict]:
    p = REG / name
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_awards(ids: dict[str, str], alias: dict[str, str]) -> None:
    """One row per (firm, award) from the raw TED and ANAC files, for the terminal's demand timeline."""
    import json
    sys.path.insert(0, str(Path(__file__).parent))
    from ted_winners import ISO3, MILITARY_CPV, first_lang, winners_of  # noqa: PLC0415

    def firm(vat: str | None, name: str, country: str) -> str | None:
        v = norm_vat(vat) if vat else None
        key = (alias.get(v) if v else None) or alias.get(f"{norm_name(html.unescape(name))}|{country}")
        return ids.get(key) if key else None

    rows, raw = [], ROOT / "data" / "raw"
    seen: set[str] = set()
    for path in sorted((raw / "ted").glob("*.jsonl")):
        for line in open(path, encoding="utf-8"):
            n = json.loads(line)
            pub = n["publication-number"]
            cpvs = sorted(set(n.get("classification-cpv") or []))
            directive = "32009L0081" in (n.get("legal-basis") or [])
            if pub in seen or not (directive or any(c.startswith(MILITARY_CPV) for c in cpvs)):
                continue
            seen.add(pub)
            ws = winners_of(n)
            val = n.get("result-value-notice")
            cur = (n.get("result-value-cur-notice") or [""])[0] if isinstance(n.get("result-value-cur-notice"), list) \
                else n.get("result-value-cur-notice")
            val = val[0] if isinstance(val, list) and val else val
            buyer = (first_lang(n.get("organisation-name-buyer")) or [""])[0]
            done = set()
            for w in ws:
                fid = firm(w["vat"], w["name"], w["country"])
                if not fid or fid in done:
                    continue
                done.add(fid)
                rows.append({"firm_id": fid, "source": "TED", "date": (n.get("publication-date") or "")[:10],
                             "ref": pub, "value_eur": val if (len(ws) == 1 and cur == "EUR" and val) else "",
                             "cpv": cpvs[0] if cpvs else "", "buyer": buyer[:80],
                             "buyer_country": ISO3.get((n.get("organisation-country-buyer") or [""])[0], "")})
    anac = raw / "anac"
    if (anac / "defence_cig.csv").exists() and (anac / "defence_winners.csv").exists():
        with open(anac / "defence_cig.csv", newline="", encoding="utf-8") as fh:
            lots = {r["cig"]: r for r in csv.DictReader(fh)}
        with open(anac / "defence_winners.csv", newline="", encoding="utf-8") as fh:
            wins = [r for r in csv.DictReader(fh) if r.get("ruolo", "") not in
                    ("IMPRESA AUSILIARIA", "PROGETTISTA INCARICATO", "SUBAPPALTATORE QUALIFICANTE IN OFFERTA")]
        per_cig: dict[str, set] = {}
        for r in wins:
            per_cig.setdefault(r["cig"], set()).add(r["codice_fiscale"])
        done_pairs = set()
        for r in wins:
            cf = (r.get("codice_fiscale") or "").strip().upper()
            lot = lots.get(r["cig"])
            if not cf or not lot or (cf, r["cig"]) in done_pairs:
                continue
            done_pairs.add((cf, r["cig"]))
            fid = firm("IT" + cf if cf.isdigit() and len(cf) == 11 else None, r.get("denominazione", ""), "IT")
            if not fid:
                continue
            try:
                val = float(lot["importo_lotto"]) / max(1, len(per_cig[r["cig"]]))
            except (TypeError, ValueError):
                val = None
            rows.append({"firm_id": fid, "source": "ANAC", "date": (lot.get("data_pubblicazione") or "")[:10],
                         "ref": r["cig"], "value_eur": round(val) if val and val < 5e9 else "",
                         "cpv": lot.get("cod_cpv", ""), "buyer": (lot.get("denominazione_amministrazione_appaltante") or "")[:80],
                         "buyer_country": "IT"})
    if not rows:
        return
    rows.sort(key=lambda r: (r["firm_id"], r["date"]))
    with open(REG / "awards.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} awards -> {(REG / 'awards.csv').relative_to(ROOT)}")


def read_terminal(name: str) -> list[dict]:
    p = ROOT / "data" / "terminal" / name
    if not p.exists():
        return []
    with open(p, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main() -> int:
    firms: dict[str, dict] = {}       # canonical key -> firm
    alias: dict[str, str] = {}        # vat / name key -> canonical key

    # filed accounts (AIDA): ATECO, owner, and the codice fiscale <-> partita IVA pairs. Big Italian
    # firms often have two different numbers (Leonardo: CF 00401990585, P.IVA 00881841001) and TED
    # uses one while ANAC uses the other; mapping P.IVA to CF merges them.
    aida = {r["codice_fiscale"].zfill(11): r for r in read_terminal("signals.csv") if r.get("codice_fiscale")}
    piva2cf = {"IT" + r["vat"].zfill(11): cf for cf, r in aida.items()
               if r.get("vat") and r["vat"].isdigit() and r["vat"].zfill(11) != cf}

    def upsert(name: str, country: str, vat: str | None, source: str, row: dict) -> None:
        name = html.unescape(html.unescape(name)).strip()   # ANAC names carry "&AMP;" and similar
        v = norm_vat(vat) if vat else None
        if v in piva2cf:
            v = "IT" + piva2cf[v]
        nk = f"{norm_name(name)}|{country}"
        key = alias.get(v) if v else None
        key = key or alias.get(nk) or (v or nk)
        f = firms.setdefault(key, {"name": name, "country": country, "vat": v or "", "sources": set(),
                                   "awards": 0, "cpv": [], "evidence": [], "size": "", "owner": "",
                                   "tax_code": "", "last_award": ""})
        if v and not f["vat"]:
            f["vat"] = v
        if v:
            alias[v] = key
        alias[nk] = key
        f["sources"].add(source)
        f["awards"] += int(row.get("awards") or 0)
        f["cpv"] += [c for c in (row.get("cpv5") or "").split(";") if c]
        f["size"] = f["size"] or row.get("size", "")
        f["owner"] = f["owner"] or row.get("owner_nationality", "")
        f["tax_code"] = f["tax_code"] or row.get("tax_code", "")
        f["last_award"] = max(f["last_award"], row.get("last_award", ""))
        if row.get("ted_notices"):
            f["evidence"].append("TED " + row["ted_notices"].split(";")[0])
        if source == "ANAC" and row.get("top_buyers"):
            f["evidence"].append("ANAC: " + row["top_buyers"].split(";")[0])

    # VAT-bearing rows first so name-only rows fold into them
    ted = sorted(read("ted_winners.csv"), key=lambda r: not r["vat"])
    for r in ted:
        if r.get("industrial") == "1":
            upsert(r["name"], r["country"], r["vat"], "TED", r)
    # the firm's whole Italian public-contract book (backlog_pipeline.py), when available
    book = {r["codice_fiscale"].zfill(11): r for r in read_terminal("backlog_IT.csv")}
    ted_vats = {norm_vat(r["vat"]) for r in ted if r["vat"]}
    dropped: list[str] = []
    not_company: list[str] = []
    local: list[str] = []

    def known(name: str, country: str, vat: str | None) -> bool:
        """Already in the registry from TED, by VAT or by name."""
        v = norm_vat(vat) if vat else None
        v = "IT" + piva2cf[v] if v in piva2cf else v
        return bool((v and v in alias) or f"{norm_name(html.unescape(html.unescape(name)).strip())}|{country}" in alias)

    for r in read("anac_defence.csv"):
        if not r["country"] or PLACEHOLDER.search(r["name"]):
            continue  # foreign firms in ANAC carry no country field; placeholder winners are data-entry stubs
        if NOT_A_COMPANY.search(r["name"]):
            not_company.append(r["name"])
            continue
        if local_only(r.get("top_buyers")) and not known(r["name"], r["country"], r["vat"] or None):
            local.append(r["name"])
            continue
        # "supply" alone would let in electricity, food and meal-voucher suppliers: require that a real
        # share of the firm's defence awards is industrial
        bl = book.get((r.get("tax_code") or "").zfill(11))
        if bl and float(bl.get("contracts") or 0) >= 200 and float(bl.get("defense_backlog_pct") or 0) < 0.02 \
                and int(r.get("awards") or 0) < 20 and (r.get("vat") or "") not in ted_vats:
            dropped.append(r["name"])   # large public supplier whose defence work is a rounding error
            continue
        if int(r.get("industrial_awards") or 0) >= INDUSTRIAL_SHARE * int(r.get("awards") or 1):
            upsert(r["name"], r["country"], r["vat"] or None, "ANAC", r)

    if dropped:
        print(f"dropped {len(dropped)} large non-defence public suppliers, e.g. {', '.join(dropped[:4])}")
    if local:
        print(f"dropped {len(local)} firms that sell only to cities, provinces and regions, e.g. {', '.join(local[:4])}")
    if not_company:
        print(f"dropped {len(not_company)} winners that are public bodies or clubs, e.g. {', '.join(not_company[:4])}")
    enrich = {e["key"]: e for e in read("enrichment.csv")}
    out = []
    for key, f in firms.items():
        cats, segs = [], []
        for c in f["cpv"]:
            for table, acc in ((CPV_CATEGORY, cats), (CPV_SEGMENT, segs)):
                hit = lookup(table, c)
                if hit and hit not in acc:
                    acc.append(hit)
        e = enrich.get(key, {})
        vat = "" if e.get("vat_valid") == "0" else f["vat"]   # VIES says it isn't a VAT number
        tc = f["tax_code"] or (f["vat"][2:] if f["vat"].startswith("IT") else "")
        acc = aida.get(tc.zfill(11)) if tc else None
        ateco = (acc or {}).get("ateco", "")
        role, note = ("distributor" if Registry.looks_like_distributor(f["name"]) else "unverified",
                      "Public procurement records; manufacturing role not verified")
        if ateco[:2].isdigit() and 10 <= int(ateco[:2]) <= 33:
            role, note = "manufacturer", f"Manufacturer by ATECO {ateco} (filed accounts); plant location not verified"
        elif ateco[:2] in ("45", "46", "47"):
            role, note = "distributor", f"Trade by ATECO {ateco}: resells, does not make"
        parent_name, parent_country, parent_src = e.get("parent_name", ""), e.get("parent_country", ""), "GLEIF"
        if not parent_name and acc and acc.get("guo_country"):
            parent_name, parent_country, parent_src = acc.get("guo_name", ""), acc["guo_country"], "AIDA"
        out.append({
            "id": "P" + hashlib.sha1(key.encode()).hexdigest()[:10],
            "name": (acc or {}).get("name") or e.get("vies_name") or f["name"],
            "vat": ("IT" + acc["vat"].zfill(11)) if acc and acc.get("vat", "").isdigit() else vat, "vat_verified": e.get("vat_valid", ""), "country": f["country"],
            # resellers ("forniture", "trading", "distribuzione") are never proposed as substitutes
            "role": role, "ateco": ateco, "categories": ";".join(cats), "certifications": "", "capacity": "unknown",
            "lead_time_weeks": "", "segments": ";".join(segs[:5]),
            "cpv5": ";".join(c for c, _ in Counter(c for c in f["cpv"] if c[:2] != "99").most_common(10)),
            "size": f["size"],
            "owner_nationality": f["owner"], "lei": e.get("lei", ""), "parent_name": parent_name,
            "parent_country": parent_country, "parent_source": parent_src if parent_name else "",
            "parent_exception": e.get("parent_exception", ""), "tax_code": tc,
            "awards": f["awards"], "last_award": f["last_award"],
            "sources": ";".join(sorted(f["sources"])), "evidence": " | ".join(f["evidence"][:2]),
            "notes": note,
            "key": key,
        })
    out.sort(key=lambda r: (-r["awards"], r["name"]))
    write_awards({r["key"]: r["id"] for r in out}, alias)
    path = REG / "suppliers_PUBLIC.csv"
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    by_src = {s: sum(1 for r in out if s in r["sources"]) for s in ("TED", "ANAC")}
    print(f"{len(out)} firms ({by_src}), {sum(1 for r in out if r['categories'])} with a component category "
          f"-> {path.relative_to(ROOT)}  [{date.today()}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
