"""Terminal data: one Firm per registry entry, joined with backlog, filed accounts and input exposure.

Files (all in data/, all optional except the registry):
  registry/suppliers_PUBLIC.csv   firms (TED, ANAC, VIES, GLEIF)              build_registry.py
  registry/awards.csv             one row per award, for the demand timeline  build_registry.py
  terminal/backlog_IT.csv         ANAC public-contract backlog per tax code   backlog_pipeline.py
  terminal/contracts_IT.csv       the contracts behind that backlog            backlog_pipeline.py
  terminal/signals.csv            filed accounts and owners (AIDA) + manual    terminal_load_aida.py
  terminal/aida_universe.csv      firms found in AIDA by sector, not tenders   terminal_load_aida.py --universe
  terminal/exposures.csv          critical inputs per firm, when known        by hand / client
  terminal/input_categories.csv   inputs and their replacement parameters     by hand (ASSUMPTION)
  terminal/trade_exposure.csv     origin shares of Italy's imports per input  geo_stress.py fetch

A firm without an exposure profile gets one inferred from what it sells (SEGMENT_INPUTS), marked
"inferred" everywhere it shows.
"""
from __future__ import annotations

import csv
import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path

from ..rules import Rules
from .model import Backlog, Capacity, Exposure, InputCategory, Signals, StressResult, capacity, simulate

DATA = Path(os.environ.get("ARSENALE_DATA", Path(__file__).resolve().parents[3] / "data"))

# What a firm cannot build without, by what it sells. A starting assumption, not a finding.
# Magnets and rare earths are left out on purpose: they reach most firms inside motors, which are
# already listed; inferring them on top double-counts the same Chinese dependency.
SEGMENT_INPUTS = {
    "military_electronics": ["integrated_circuits", "printed_circuits", "connectors", "radio_modules"],
    "electronics_telecom": ["integrated_circuits", "printed_circuits", "radio_modules"],
    "computing": ["integrated_circuits", "printed_circuits"],
    "instruments_optics": ["cameras", "integrated_circuits"],
    "aerospace": ["integrated_circuits", "carbon_fibre", "titanium", "connectors"],
    "military_vehicles": ["electric_motors", "li_ion_cells", "integrated_circuits", "connectors"],
    "vehicles": ["electric_motors", "li_ion_cells", "integrated_circuits"],
    "naval": ["electric_motors", "integrated_circuits", "connectors"],
    "weapons_ammunition": ["nitrocellulose", "propellants", "tungsten"],
    "electrical": ["connectors", "electric_motors"],
    "machinery": ["electric_motors"],
    "mro_military": ["connectors", "integrated_circuits"],
}
# Sector codes (ATECO 2007, first 4 digits) for firms found in AIDA rather than in tenders.
ATECO_SEGMENTS = {
    "2540": ("weapons_ammunition",), "3040": ("military_vehicles",), "3011": ("naval",), "3012": ("naval",),
    "3030": ("aerospace",), "3316": ("aerospace", "mro"), "3315": ("naval", "mro"), "2651": ("instruments_optics",),
    "2670": ("instruments_optics",), "2630": ("electronics_telecom",), "2611": ("electronics_telecom",),
    "2612": ("electronics_telecom",), "2620": ("computing",), "2511": ("machinery",), "2562": ("machinery",),
    "2899": ("machinery",), "2711": ("electrical",), "2790": ("electrical",),
}
MILITARY = {"weapons_ammunition", "military_vehicles", "naval", "aerospace", "military_electronics", "mro_military"}
SEGMENT_LABELS = {
    "weapons_ammunition": "Weapons and ammunition", "military_vehicles": "Military vehicles", "naval": "Naval",
    "aerospace": "Aerospace", "military_electronics": "Military electronics", "mro_military": "Military MRO",
    "electronics_telecom": "Electronics and telecom", "computing": "Computing", "instruments_optics": "Instruments and optics",
    "electrical": "Electrical equipment", "machinery": "Machinery", "vehicles": "Vehicles", "software": "Software",
    "it_services": "IT services", "research": "Research", "soldier_equipment": "Soldier equipment", "mro": "MRO",
}


def _f(v) -> float | None:
    try:
        x = float(str(v).replace(",", ".")) if v not in (None, "") else None
    except ValueError:
        return None
    return x if x == x else None   # drop NaN


def _split(v: str | None) -> tuple[str, ...]:
    return tuple(x for x in (v or "").split(";") if x)


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        head = fh.readline()
        fh.seek(0)
        return list(csv.DictReader(fh, delimiter=";" if head.count(";") > head.count(",") else ","))


@dataclass
class Award:
    date: str
    source: str
    ref: str
    value_eur: float | None
    cpv: str
    buyer: str
    buyer_country: str = ""


@dataclass
class Firm:
    id: str
    name: str
    country: str
    vat: str
    tax_code: str
    role: str
    categories: tuple[str, ...]
    segments: tuple[str, ...]
    size: str
    sources: tuple[str, ...]
    evidence: str
    lei: str
    parent_name: str
    parent_country: str
    owner_nationality: str
    awards: int
    last_award: str
    signals: Signals = field(default_factory=Signals)
    backlog: Backlog | None = None
    exposures: list[Exposure] = field(default_factory=list)
    capacity: Capacity | None = None
    parent_exception: str = ""    # GLEIF reason for not reporting a parent (NON_PUBLIC = withheld)
    cpv: tuple[str, ...] = ()     # 5-digit CPV classes of what it sold, most frequent first
    report: list[dict] = field(default_factory=list)   # capacity signals read in the annual report
    fin: dict = field(default_factory=dict)            # the firm's row of filed-accounts data (AIDA), as read
    aida_only: bool = False                            # found through AIDA by sector, never in a public tender

    @property
    def report_verdict(self) -> str:
        """What the annual report says about capacity: full, at_limit, room, room_coming, unclear, or none."""
        return self.report[0]["verdict"] if self.report else "none"
    filing: dict | None = None    # capacity signals read from its annual report (extract_signals.py)

    @property
    def control_country(self) -> str | None:
        for c in (self.parent_country, self.owner_nationality):
            if c and c != self.country:
                return c
        return None

    @property
    def defence_specialist(self) -> bool:
        if self.aida_only:      # a sector code alone proves defence only for arms and military vehicles
            return (self.fin.get("ateco") or "")[:4] in ("2540", "3040")
        return bool(set(self.segments) & MILITARY)

    @property
    def exposure_source(self) -> str:
        srcs = {e.source for e in self.exposures}
        return "none" if not srcs else "inferred" if srcs == {"inferred"} else "profiled"


class Terminal:
    def __init__(self, data_dir: Path | None = None, as_of: date | None = None, params: dict | None = None):
        self.dir = Path(data_dir or DATA)
        self.as_of = as_of or date.today()
        self.params = params or {}
        self.cats = self._load_cats()
        self.aliases: dict[str, str] = {}
        self.firms = self._merge_duplicates(self._load_firms())
        self.by_id = {f.id: f for f in self.firms}
        self.by_id.update({a: self.by_id[c] for a, c in self.aliases.items()})   # old links keep working

    # ---------------------------------------------------------------- loading
    def _load_cats(self) -> dict[str, InputCategory]:
        cats = {r["category"]: InputCategory(r["category"], r["label"], float(r["replace_months"]),
                                             float(r.get("replace_ceiling") or 1), float(r["stock_months"]))
                for r in _read(self.dir / "terminal" / "input_categories.csv")}
        for r in _read(self.dir / "terminal" / "trade_exposure.csv"):
            c = cats.get(r["category"])
            if not c or not r.get("origin"):
                continue
            c.direct[r["origin"]] = float(r["direct_share"])
            c.lookthrough[r["origin"]] = float(r["lookthrough_share"])
            c.labels[r["origin"]] = r.get("origin_label") or r["origin"]
            c.year = int(r["year"]) if r.get("year") else c.year
        return cats

    def _load_firms(self) -> list[Firm]:
        backlog = {r["codice_fiscale"].zfill(11): r for r in _read(self.dir / "terminal" / "backlog_IT.csv")}
        signals = {}
        for r in _read(self.dir / "terminal" / "signals.csv"):
            k = (r.get("codice_fiscale") or r.get("vat") or "").strip()
            if k:
                signals[k.zfill(11) if k.isdigit() else k.upper()] = r
        explicit = defaultdict(list)
        for r in _read(self.dir / "terminal" / "exposures.csv"):
            if r.get("critical", "1").lower() in ("0", "no", "false"):
                continue
            mix = {}
            for part in filter(None, (r.get("origin_override") or "").split(";")):
                k, v = part.split(":")
                mix[k.strip().upper()] = float(v)
            k = (r.get("codice_fiscale") or r.get("vat") or r.get("firm_id") or "").strip()
            explicit[k.zfill(11) if k.isdigit() else k].append(
                Exposure(r["category"].strip(), _f(r.get("stock_months")), mix or None, r.get("source") or "analyst"))

        report = defaultdict(list)
        for r in _read(self.dir / "terminal" / "report_signals.csv"):
            k = r["firm"].strip()
            report[k.zfill(11) if k.isdigit() else k].append(r)
        firms = []
        registry = _read(self.dir / "registry" / "suppliers_PUBLIC.csv")
        known = {(r.get("tax_code") or "").zfill(11) for r in registry if r.get("tax_code")}
        known |= {(r.get("vat") or "").upper().removeprefix("IT") for r in registry if r.get("vat")}
        for u in _read(self.dir / "terminal" / "aida_universe.csv"):
            cf = (u.get("codice_fiscale") or "").strip()
            cf = cf.zfill(11) if cf.isdigit() else cf
            if not cf or cf in known or (u.get("vat") or "").upper().removeprefix("IT") in known:
                continue
            known.add(cf)
            at = (u.get("ateco") or "").replace(".", "")
            registry.append({"id": f"A{cf}", "name": u.get("name") or cf, "country": "IT", "vat": u.get("vat", ""),
                             "tax_code": cf, "role": "manufacturer" if at[:2].isdigit() and 10 <= int(at[:2]) <= 33
                             else "unverified", "segments": ";".join(ATECO_SEGMENTS.get(at[:4], ())),
                             "sources": "AIDA", "evidence": f"ATECO {at}: not found in public defence tenders",
                             "_aida_only": "1"})
        for r in registry:
            tc = (r.get("tax_code") or "").zfill(11) if r.get("tax_code") else ""
            f = Firm(
                id=r["id"], name=re.sub(r"^[A-Z]{2}_(?=\S)", "", r["name"]),   # TED lot prefix "DE_B & T AG"
                country=r["country"], vat=r.get("vat", ""), tax_code=tc,
                role=r.get("role", "unverified"), categories=_split(r.get("categories")),
                segments=_split(r.get("segments")), size=r.get("size", ""), sources=_split(r.get("sources")),
                evidence=r.get("evidence", ""), lei=r.get("lei", ""), parent_name=r.get("parent_name", ""),
                parent_country=(r.get("parent_country") or "").upper(),
                owner_nationality=(r.get("owner_nationality") or "").upper(),
                awards=int(r.get("awards") or 0), last_award=r.get("last_award", ""),
                parent_exception=r.get("parent_exception", ""), cpv=_split(r.get("cpv5")),
                aida_only=bool(r.get("_aida_only")),
            )
            s = signals.get(tc) or signals.get(f.vat) or signals.get(f.id)
            if s:
                f.fin = s
                ad = s.get("announced_capacity_date") or ""
                f.signals = Signals(
                    _f(s.get("revenue_eur")), int(_f(s.get("revenue_year")) or 0) or None, _f(s.get("headcount")),
                    _f(s.get("capex_eur")), _f(s.get("open_production_roles")), _f(s.get("reported_backlog_eur")),
                    _f(s.get("announced_capacity_eur")), date.fromisoformat(ad[:10]) if ad[:4].isdigit() else None,
                    s.get("source_notes") or "AIDA")
            b = backlog.get(tc)
            if b and _f(b.get("backlog_eur")) is not None:
                f.backlog = Backlog(_f(b.get("backlog_eur")) or 0, _f(b.get("committed_12m_eur")) or 0,
                                    _f(b.get("backlog_high_conf_pct")) or 0, _f(b.get("defense_backlog_pct")),
                                    int(_f(b.get("active_contracts")) or 0))
            f.exposures = explicit.get(tc) or explicit.get(f.vat) or explicit.get(f.id) or self.infer_exposure(f)
            f.report = report.get(tc) or report.get(f.id) or []
            # reviewed annual-report facts (data/terminal/report_signals.csv). The automatic extractor's
            # output (filing_signals.json) is only a candidate list: its numbers are not used unreviewed.
            for r in f.report:
                v = _f(r.get("value_eur"))
                if v and r["signal"] == "output_value" and v > (f.signals.revenue_eur or 0):
                    f.signals.revenue_eur = v      # long contracts: production value measures activity
                if v and r["signal"] in ("order_horizon", "order_drop") and not f.signals.reported_backlog_eur:
                    f.signals.reported_backlog_eur = v
                if r["signal"] == "controlled_by" and r.get("country") and not f.parent_country:
                    f.parent_name, f.parent_country = r["finding"].replace("Owned by ", "").split(" (")[0], r["country"]
            f.capacity = capacity(f.signals, f.backlog, self.as_of, self.params)
            f.capacity.filing_status = {"full": "full", "at_limit": "full", "room": "room",
                                        "room_coming": "expanding"}.get(f.report_verdict, "")
            firms.append(f)
        return firms

    def _merge_duplicates(self, firms: list[Firm]) -> list[Firm]:
        """TED often names a winner without a VAT number, so one firm can sit in the registry twice: once
        identified (ANAC, VIES) and once by name only. Same name and country, at most one identified entry:
        fold the others into it. Two identified entries are left apart: they may be different firms."""
        import re
        import unicodedata

        def key(f: Firm) -> tuple[str, str]:
            n = unicodedata.normalize("NFKD", f.name).casefold()
            n = re.sub(r"[^\w]", "", n)
            n = re.sub(r"(srl|spa|srls|snc|sas|societaaresponsabilitalimitata|societaperazioni|gmbh|ag|sa|sau|"
                       r"bv|nv|ab|aktiebolag|as|oy|sro|spzoo|ltd|limited|epe|ae)$", "", n)
            return n, f.country

        groups: dict[tuple[str, str], list[Firm]] = defaultdict(list)
        for f in firms:
            k = key(f)
            if len(k[0]) >= 4:
                groups[k].append(f)
        drop: set[str] = set()
        for g in groups.values():
            if len(g) < 2 or sum(1 for f in g if f.tax_code or f.vat) > 1:
                continue
            g.sort(key=lambda f: (not (f.tax_code or f.vat), -f.awards))
            keep = g[0]
            for f in g[1:]:
                self.aliases[f.id] = keep.id
                drop.add(f.id)
                keep.awards += f.awards
                keep.last_award = max(keep.last_award, f.last_award)
                keep.sources = tuple(dict.fromkeys(keep.sources + f.sources))
                keep.segments = tuple(dict.fromkeys(keep.segments + f.segments))
                keep.categories = tuple(dict.fromkeys(keep.categories + f.categories))
                keep.cpv = tuple(dict.fromkeys(keep.cpv + f.cpv))
                if not keep.exposures or keep.exposure_source == "inferred":
                    keep.exposures = self.infer_exposure(keep) or keep.exposures
        return [f for f in firms if f.id not in drop]

    def infer_exposure(self, f: Firm) -> list[Exposure]:
        seen, out = set(), []
        for s in f.segments:
            for c in SEGMENT_INPUTS.get(s, []):
                if c in self.cats and c not in seen:
                    seen.add(c)
                    out.append(Exposure(c, source="inferred"))
        return out

    # ---------------------------------------------------------------- awards
    @cached_property
    def _awards(self) -> dict[str, list[Award]]:
        out: dict[str, list[Award]] = defaultdict(list)
        for r in _read(self.dir / "registry" / "awards.csv"):
            out[r["firm_id"]].append(Award(r["date"], r["source"], r["ref"], _f(r.get("value_eur")),
                                           r.get("cpv", ""), r.get("buyer", ""), r.get("buyer_country", "")))
        for a, c in self.aliases.items():
            if a in out:
                out[c].extend(out.pop(a))
        for v in out.values():
            v.sort(key=lambda a: a.date, reverse=True)
        return out

    def awards_of(self, firm_id: str) -> list[Award]:
        return self._awards.get(firm_id, [])

    @cached_property
    def _contracts(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = defaultdict(list)
        for r in _read(self.dir / "terminal" / "contracts_IT.csv"):
            out[r["codice_fiscale"].zfill(11)].append(r)
        return out

    def contracts_of(self, f: Firm) -> list[dict]:
        rows = self._contracts.get(f.tax_code, []) if f.tax_code else []
        return sorted(rows, key=lambda r: -(_f(r.get("backlog_eur")) or 0))

    # ---------------------------------------------------------------- search
    def search(self, q: str = "", category: str = "", segment: str = "", country: str = "", status: str = "",
               report: str = "",
               control: str = "", specialist: bool = False, rules: Rules | None = None) -> list[Firm]:
        ql = q.lower().strip()
        out = []
        for f in self.firms:
            if f.role == "distributor":
                continue
            if ql and ql not in f.name.lower() and ql not in f.vat.lower() and ql != f.tax_code:
                continue
            if category and category not in f.categories:
                continue
            if segment and segment not in f.segments:
                continue
            if country and f.country != country:
                continue
            if status and (f.capacity.status if f.capacity else "unknown") != status:
                continue
            if report and (f.report_verdict != report if report != "any" else not f.report):
                continue
            if specialist and not f.defence_specialist:
                continue
            if control == "eligible" and rules and f.control_country and f.control_country not in rules.eligible:
                continue
            if control == "foreign" and not f.control_country:
                continue
            out.append(f)
        out.sort(key=lambda f: (not f.report, f.capacity.saturation is None, not f.defence_specialist, -f.awards,
                                f.name))
        return out

    def countries(self) -> list[tuple[str, int]]:
        c: dict[str, int] = defaultdict(int)
        for f in self.firms:
            c[f.country] += 1
        return sorted(c.items(), key=lambda x: -x[1])

    def coverage(self) -> dict:
        return {
            "firms": sum(1 for f in self.firms if not f.aida_only),
            "aida_only": sum(1 for f in self.firms if f.aida_only),
            "with_revenue": sum(1 for f in self.firms if f.signals.revenue_eur),
            "with_backlog": sum(1 for f in self.firms if f.backlog and f.backlog.backlog_eur > 0),
            "with_capacity": sum(1 for f in self.firms if f.capacity and f.capacity.saturation is not None),
            "with_parent": sum(1 for f in self.firms if f.parent_name or f.owner_nationality),
            "profiled": sum(1 for f in self.firms if f.exposure_source == "profiled"),
        }

    # ---------------------------------------------------------------- stress across firms
    def stress(self, blocked: frozenset[str], duration: int, lookthrough: bool = True, stock_mult: float = 1.0,
               firms: list[Firm] | None = None) -> list[tuple[Firm, "StressResult"]]:
        key = (blocked, duration, lookthrough, stock_mult)
        cache = self.__dict__.setdefault("_stress_cache", {})
        if key not in cache:
            if len(cache) > 32:
                cache.clear()
            cache[key] = {f.id: simulate(f.exposures, self.cats, set(blocked), duration, f.capacity, lookthrough,
                                         stock_mult)
                          for f in self.firms if f.exposures and f.role != "distributor"}
        res = cache[key]
        pool = firms if firms is not None else self.firms
        return [(f, res[f.id]) for f in pool if f.id in res]

    def origins(self, top: int = 14) -> list[tuple[str, str, float]]:
        """Countries that supply the most across inputs (max look-through share), for the scenario picker."""
        best: dict[str, float] = defaultdict(float)
        labels: dict[str, str] = {}
        for c in self.cats.values():
            for k, v in c.lookthrough.items():
                best[k] = max(best[k], v)
                labels[k] = c.labels.get(k, k)
        return sorted(((k, labels[k], v) for k, v in best.items()), key=lambda x: -x[2])[:top]

    # ---------------------------------------------------------------- investor view
    @cached_property
    def capex_medians(self) -> dict[str, float]:
        from .invest import capex_medians
        return capex_medians(self.firms)

    @cached_property
    def operating_names(self) -> frozenset[str]:
        from .invest import _norm
        return frozenset(_norm(f.name) for f in self.firms if f.signals.revenue_eur)

    def investor(self, f: Firm, eligible: frozenset[str]) -> dict:
        cache = self.__dict__.setdefault("_inv_cache", {})
        if f.id not in cache:
            from .invest import profile
            cache[f.id] = profile(self, f, eligible)
        return cache[f.id]

    @cached_property
    def _idf(self) -> dict[str, float]:
        """Rarer CPV classes say more about what a firm does: '35330 ammunition' beats '50000 repairs'."""
        import math
        df: dict[str, int] = defaultdict(int)
        for f in self.firms:
            for c in set(f.cpv):
                df[c] += 1
        n = len(self.firms) or 1
        return {c: math.log(n / k) for c, k in df.items()}

    # ---------------------------------------------------------------- open tenders
    @cached_property
    def tenders(self) -> list:
        """Open tenders (TED), soonest deadline first. Closed ones in the file are dropped."""
        from .tenders import load
        ts = [x for x in load(self.dir / "terminal" / "tenders.csv") if x.is_open(self.as_of)]
        return sorted(ts, key=lambda x: (x.deadline, x.ref))

    def tender(self, ref: str):
        return next((x for x in self.tenders if x.ref == ref), None)

    @cached_property
    def _cpv_index(self) -> dict[str, list[Firm]]:
        out: dict[str, list[Firm]] = defaultdict(list)
        for f in self.firms:
            for c in set(f.cpv):
                out[c].append(f)
        return out

    def _class_matches(self, k: str) -> list[str]:
        """The firms' 5-digit classes that a tender class matches, up or down the CPV tree."""
        cache = self.__dict__.setdefault("_cm_cache", {})
        if k not in cache:
            cache[k] = [c for c in self._cpv_index
                        if c.startswith(k) or (len(g := c.rstrip("0")) >= 3 and k.startswith(g))]
        return cache[k]

    def _class_df(self, k: str) -> int:
        """How many firms have sold something a tender class matches."""
        cache = self.__dict__.setdefault("_df_cache", {})
        if k not in cache:
            cache[k] = len({f.id for c in self._class_matches(k) for f in self._cpv_index[c]})
        return cache[k]

    def tender_weights(self, tender) -> dict[str, float]:
        from .tenders import weights
        cache = self.__dict__.setdefault("_w_cache", {})
        if tender.ref not in cache:
            n = sum(1 for f in self.firms if f.cpv) or 1
            cache[tender.ref] = weights(tender, self._class_df, n)
        return cache[tender.ref]

    def bidders(self, tender, eligible: frozenset[str]) -> list[tuple[Firm, float, tuple[str, ...], int]]:
        """Firms in an eligible country that have sold what the tender buys: (firm, fit, classes matched,
        awards in those classes). Best fit first, then the longest track record in what the tender buys,
        then firms with room. Resellers are left out."""
        from .tenders import MIN_FIT, track_record
        cache = self.__dict__.setdefault("_bid_cache", {})
        if tender.ref in cache:
            return cache[tender.ref]
        w = self.tender_weights(tender)
        tot = sum(w.values()) or 1
        hits: dict[str, set[str]] = defaultdict(set)
        for k in w:
            for c in self._class_matches(k):
                for f in self._cpv_index[c]:
                    hits[f.id].add(k)
        rank = {"room": 0, "expanding": 1, "unknown": 2, "check": 2, "tight": 3, "full": 4, "saturated": 4}
        out = []
        for fid, ks in hits.items():
            f = self.by_id[fid]
            score = sum(w[k] for k in ks) / tot
            if score < MIN_FIT or f.role == "distributor" or f.country not in eligible:
                continue
            hit = tuple(k for k in w if k in ks)
            out.append((f, score, hit, track_record(self.awards_of(f.id), hit)))
        out.sort(key=lambda x: (-round(x[1], 1), -x[3], rank[x[0].capacity.status if x[0].capacity else "unknown"],
                                x[0].name))
        cache[tender.ref] = out
        return out

    def tenders_for(self, f: Firm, eligible: frozenset[str]) -> list[tuple]:
        """Open tenders this firm could bid for, from what it has sold: (tender, fit, classes matched).
        Catch-all frameworks, standing qualification systems and tenders with only generic codes are left
        out: they fit almost everyone."""
        from .tenders import MIN_FIT, fit
        if not f.cpv or f.role == "distributor" or f.country not in eligible:
            return []
        out = []
        for x in self.tenders:
            if x.noise(self.as_of):
                continue
            score, hit = fit(x, f.cpv, self.tender_weights(x))
            if score >= MIN_FIT:
                out.append((x, score, hit))
        out.sort(key=lambda r: (-round(r[1], 2), r[0].deadline))
        return out

    def alternatives(self, f: Firm, eligible: frozenset[str], n: int = 8) -> list[tuple[Firm, float]]:
        """Firms that sold the same things, in an eligible country and not controlled from outside it.

        Similarity = IDF-weighted Jaccard overlap of 5-digit CPV classes (what was actually bought from
        them). A defence specialist only gets defence specialists as alternatives."""
        idf = self._idf
        a = set(f.cpv)
        if not a:
            return []
        wa = sum(idf.get(c, 0) for c in a)
        rank = {"room": 0, "expanding": 1, "unknown": 2, "check": 2, "tight": 3, "full": 4, "saturated": 4}
        out = []
        for g in self.firms:
            if g.id == f.id or g.role == "distributor" or g.name == f.name or g.country not in eligible:
                continue
            if g.control_country and g.control_country not in eligible:
                continue
            if f.defence_specialist and not g.defence_specialist:
                continue
            b = set(g.cpv)
            common = a & b
            if not common:
                continue
            inter = sum(idf.get(c, 0) for c in common)
            union = wa + sum(idf.get(c, 0) for c in b - a)
            if union > 0 and inter / union >= 0.1:
                out.append((g, inter / union))
        # firms with room first, then by overlap
        out.sort(key=lambda x: (rank[x[0].capacity.status if x[0].capacity else "unknown"], -x[1], -x[0].awards))
        return out[:n]
