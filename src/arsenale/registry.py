"""Supplier registry: the slice of the industrial graph Content Check needs.

v0.1 reads two CSV files. Later the same interface sits on top of the graph database.
"""
from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz, process

DATA = Path(__file__).resolve().parents[2] / "data"

LEGAL_SUFFIXES = re.compile(
    r"\b(s\.?\s?r\.?\s?l\.?s?|s\.?\s?p\.?\s?a\.?|s\.?\s?a\.?\s?s\.?|s\.?\s?n\.?\s?c\.?|gmbh|ag|kg|se|sas|sarl|sa|sl|"
    r"ltd|limited|plc|inc|corp|corporation|co|llc|bv|nv|oy|ab|as|aps|uab|sp\.?\s?z\s?o\.?\s?o\.?|kft|spol|"
    r"unipersonale|company|group)\b\.?",
    re.IGNORECASE,
)

DISTRIBUTOR_HINTS = re.compile(r"distribu|trading|commerciale|wholesale|forniture|supply|import|export", re.I)


def norm_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    s = LEGAL_SUFFIXES.sub(" ", s.lower())
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_vat(vat: str | None) -> str | None:
    if not vat:
        return None
    s = re.sub(r"[^0-9A-Za-z]", "", str(vat)).upper()
    if s.isdigit() and len(s) == 11:  # Italian partita IVA typed without the IT prefix
        s = "IT" + s
    return s or None


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    vat: str | None
    country: str
    role: str                     # manufacturer | distributor
    categories: tuple[str, ...]
    certifications: tuple[str, ...]
    capacity: str                 # spare | tight | unknown
    lead_time_weeks: float | None
    notes: str = ""

    @property
    def is_distributor(self) -> bool:
        return self.role == "distributor"


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    requal_months: float
    eu_premium_pct: float


@dataclass
class Match:
    supplier: Supplier | None
    method: str        # vat | exact_name | fuzzy | none
    score: float       # 0-100
    candidates: list[tuple[str, float]] = field(default_factory=list)

    @property
    def confident(self) -> bool:
        return self.supplier is not None and self.method in ("vat", "exact_name", "fuzzy") and self.score >= 90


class Registry:
    def __init__(self, suppliers: list[Supplier], categories: list[Category], source: str = ""):
        self.suppliers = suppliers
        self.categories = {c.id: c for c in categories}
        self.source = source
        self._by_vat = {s.vat: s for s in suppliers if s.vat}
        self._names = {norm_name(s.name): s for s in suppliers}

    # ---------------------------------------------------------------- lookup
    def match(self, name: str | None, vat: str | None = None) -> Match:
        v = norm_vat(vat)
        if v and v in self._by_vat:
            return Match(self._by_vat[v], "vat", 100.0)
        n = norm_name(name or "")
        if not n:
            return Match(None, "none", 0.0)
        if n in self._names:
            return Match(self._names[n], "exact_name", 100.0)
        found = process.extract(n, list(self._names), scorer=fuzz.token_sort_ratio, limit=3)
        cands = [(self._names[k].name, round(score, 1)) for k, score, _ in found]
        if found and found[0][1] >= 90:
            return Match(self._names[found[0][0]], "fuzzy", round(found[0][1], 1), cands)
        return Match(None, "none", round(found[0][1], 1) if found else 0.0, cands)

    def category(self, cid: str | None) -> Category:
        return self.categories.get(cid or "") or self.categories.get("other") or Category("other", "Other", 4, 0.10)

    def substitutes(self, category: str, eligible: frozenset[str], exclude_ids: set[str] = frozenset(),
                    limit: int = 3) -> list[Supplier]:
        """Eligible-origin manufacturers in the same category; spare capacity first, then shorter lead time."""
        pool = [s for s in self.suppliers
                if category in s.categories and s.country in eligible and not s.is_distributor
                and s.id not in exclude_ids]
        rank = {"spare": 0, "unknown": 1, "tight": 2}
        pool.sort(key=lambda s: (rank.get(s.capacity, 1), s.lead_time_weeks or 99, s.name))
        return pool[:limit]

    @staticmethod
    def looks_like_distributor(name: str | None) -> bool:
        return bool(name and DISTRIBUTOR_HINTS.search(name))


def _split(v: str | None) -> tuple[str, ...]:
    return tuple(x.strip() for x in (v or "").split(";") if x.strip())


def load_registry(suppliers_csv: str | Path | None = None, categories_csv: str | Path | None = None) -> Registry:
    sp = Path(suppliers_csv or DATA / "suppliers_SAMPLE.csv")
    cp = Path(categories_csv or DATA / "categories.csv")
    with open(cp, newline="", encoding="utf-8") as fh:
        cats = [Category(r["category"], r["label"], float(r["requal_months"]), float(r["eu_premium_pct"]))
                for r in csv.DictReader(fh)]
    sups = []
    with open(sp, newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            sups.append(Supplier(
                id=r["id"], name=r["name"].strip(), vat=norm_vat(r.get("vat")), country=r["country"].strip().upper(),
                role=(r.get("role") or "manufacturer").strip().lower(), categories=_split(r.get("categories")),
                certifications=_split(r.get("certifications")), capacity=(r.get("capacity") or "unknown").strip(),
                lead_time_weeks=float(r["lead_time_weeks"]) if r.get("lead_time_weeks") else None,
                notes=r.get("notes", ""),
            ))
    return Registry(sups, cats, source=sp.name)
