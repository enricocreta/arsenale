"""Open defence tenders (TED) and the firms that could bid for them.

A firm fits a tender when it has already sold what the tender buys: the tender's CPV codes are matched
against the 5-digit CPV classes of the firm's past awards. Codes are hierarchical, so a tender for
'35300000 weapons, ammunition' fits a firm that sold '35330 ammunition', and the other way round. Each
tender code is weighted by how rare its class is among firms (IDF), so 'ammunition' counts for more
than 'repair services'.

Fit = weighted share of the tender's codes the firm has sold. It shows a firm *could* bid, from what it
sold before. It says nothing about certifications, security clearance or the buyer's national rules.

File: data/terminal/tenders.csv, from pipelines/registry/ted_tenders.py. Optional.
"""
from __future__ import annotations

import csv
import math
import statistics
from dataclasses import dataclass
from datetime import date
from pathlib import Path

BROAD = 12          # a notice with more CPV classes than this is a catch-all framework, not a buying signal
STANDING = 365      # a deadline further away than this is a qualification system or a long DPS
MIN_FIT = 0.5       # share of the tender's (weighted) codes a firm must have sold
MILITARY = ("353", "354", "355", "356", "357")   # weapons, vehicles, ships, aircraft, electronics (military)
PROCEDURES = {"open": "Open", "restricted": "Restricted", "neg-w-call": "Negotiated", "comp-dial": "Competitive dialogue",
              "innovation": "Innovation partnership", "neg-wo-call": "Negotiated without call", "oth-single": "Other",
              "oth-mult": "Other"}


@dataclass(frozen=True)
class Tender:
    ref: str
    published: str
    deadline: date | None
    deadline_kind: str            # "requests" (to participate) or "tenders"
    title: str
    subject: str                  # English CPV label of the main code
    buyer: str
    buyer_country: str
    cpv: tuple[str, ...]          # 8-digit codes as published
    legal_basis: str
    procedure: str
    value: float | None
    currency: str

    @property
    def classes(self) -> tuple[str, ...]:
        """The codes cut to their meaningful prefix: trailing zeros dropped, never shorter than 3 digits."""
        out = []
        for c in self.cpv:
            k = c[:5].rstrip("0")
            k = k if len(k) >= 3 else c[:3]
            if k not in out:
                out.append(k)
        return tuple(out)

    @property
    def defence_directive(self) -> bool:
        return "32009L0081" in self.legal_basis

    @property
    def broad(self) -> bool:
        return len({c[:5] for c in self.cpv}) > BROAD

    @property
    def generic(self) -> bool:
        """Only division-level codes, the top of the CPV tree ('50000000' repair services, '45000000'
        construction, '48000000' software): a firm that ever did repairs 'fits', so the match says nothing
        about who should bid. Military divisions are never generic."""
        return bool(self.classes) and all(len(k) == 3 and k.endswith("0") and not k.startswith(MILITARY)
                                          for k in self.classes)

    def noise(self, as_of: date) -> str:
        """Why the tender is hidden by default, or '' when it is a real buying signal."""
        if self.broad:
            return "Catch-all framework"
        if self.standing(as_of):
            return "Standing qualification"
        if self.generic:
            return "Generic codes only"
        return ""

    @property
    def url(self) -> str:
        return f"https://ted.europa.eu/en/notice/-/detail/{self.ref}"

    @property
    def procedure_label(self) -> str:
        return PROCEDURES.get(self.procedure, self.procedure.replace("-", " ").capitalize())

    def days_left(self, as_of: date) -> int | None:
        return (self.deadline - as_of).days if self.deadline else None

    def standing(self, as_of: date) -> bool:
        d = self.days_left(as_of)
        return d is not None and d > STANDING

    def is_open(self, as_of: date) -> bool:
        d = self.days_left(as_of)
        return d is not None and d >= 0


def _f(v: str) -> float | None:
    try:
        return float(v) if v else None
    except ValueError:
        return None


def load(path: Path) -> list[Tender]:
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            try:
                dl = date.fromisoformat(r["deadline"]) if r.get("deadline") else None
            except ValueError:
                dl = None
            out.append(Tender(r["ref"], r.get("published", ""), dl, r.get("deadline_kind", ""), r.get("title", ""),
                              r.get("subject", ""), r.get("buyer", ""), r.get("buyer_country", ""),
                              tuple(c for c in (r.get("cpv") or "").split(";") if c), r.get("legal_basis", ""),
                              r.get("procedure", ""), _f(r.get("value", "")), r.get("currency", "")))
    return out


# ---------------------------------------------------------------- matching
def _hits(k: str, firm_cpv) -> bool:
    """Does a tender class match any of the firm's 5-digit classes, in either direction of the hierarchy?"""
    for c in firm_cpv:
        if c.startswith(k):
            return True
        g = c.rstrip("0")
        if len(g) >= 3 and k.startswith(g):
            return True
    return False


def weights(t: Tender, df, n: int) -> dict[str, float]:
    """Weight per tender class: log(n / firms whose sales match it), with the same two-way prefix rule as
    the fit. A generic code ('500' repair services) matches many firms and weighs little; a specific one
    ('35331' cartridges) matches few and weighs a lot. A class no firm ever sold takes the median of the
    tender's other weights, so it still counts against the fit.

    df(k) gives the number of firms matching class k; n is the number of firms with any CPV class."""
    raw = {k: df(k) for k in t.classes}
    w = {k: math.log(n / d) for k, d in raw.items() if d}
    fill = statistics.median(w.values()) if w else 1.0
    return {k: w.get(k, fill) for k in t.classes}


def fit(t: Tender, firm_cpv, w: dict[str, float]) -> tuple[float, tuple[str, ...]]:
    """(share of the tender's weighted codes the firm has sold, the classes matched)."""
    if not firm_cpv or not w:
        return 0.0, ()
    hit = tuple(k for k in w if _hits(k, firm_cpv))
    tot = sum(w.values())
    return (sum(w[k] for k in hit) / tot if tot else 0.0), hit


def track_record(awards, classes) -> int:
    """How many of the firm's awards carry one of the matched classes."""
    return sum(1 for a in awards if a.cpv and _hits_one(a.cpv[:5], classes))


def _hits_one(c: str, classes) -> bool:
    g = c.rstrip("0")
    return any(c.startswith(k) or (len(g) >= 3 and k.startswith(g)) for k in classes)
