"""Which parts to switch to a European source first, and which origins to confirm before switching anything.

Candidates are scored by European content gained per month of switching pain (pain = requalification
months x (1 + expected price premium), worse when the substitute's capacity is tight).

The plan itself answers a different question: what is the fastest route to the threshold? It tries the
shortest requalification horizon first and only reaches for long requalifications (radios, crypto) when
nothing quicker gets there. A restricted origin is always switched, whatever it costs.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..registry import Registry
from ..rules import AGREEMENT, ELIGIBLE, NON_ELIGIBLE, RESTRICTED, REVIEW, UNKNOWN, Rules
from .engine import HIGH, MEDIUM, AuditResult, ResolvedLine

TIGHT_CAPACITY_PENALTY = 1.3


@dataclass
class Substitute:
    supplier_id: str
    name: str
    country: str
    certifications: list[str]
    capacity: str
    requal_months: float
    premium_pct: float
    verified: bool = True              # False: seen in public procurement records, manufacturing not confirmed


@dataclass
class Candidate:
    row: int
    label: str
    value: float
    origin_class: str
    country: str | None
    category_label: str
    forced: bool                       # restricted origin: must go
    substitutes: list[Substitute] = field(default_factory=list)
    score: float = 0.0                 # euro of eligible content gained per month-equivalent of pain
    pain: float = 0.0

    @property
    def has_substitute(self) -> bool:
        return bool(self.substitutes)


@dataclass
class PlanStep:
    row: int
    label: str
    substitute: str
    added_cost: float
    requal_months: float
    confirmed_share_after: float


@dataclass
class Plan:
    target: float
    candidates: list[Candidate]
    confirmations: list[int]          # rows whose origin to confirm first
    steps: list[PlanStep]             # swaps to reach the threshold, worst case for the unknowns
    reaches_threshold: bool
    added_cost: float
    longest_requal_months: float
    no_substitute: list[int]          # rows with no eligible substitute in the registry: real bottlenecks

    def to_dict(self) -> dict:
        return asdict(self)


def _counts_against_floor(l: ResolvedLine) -> bool:
    return not (l.origin_class == ELIGIBLE and l.confidence in (HIGH, MEDIUM))


def build_plan(audit: AuditResult, registry: Registry, rules: Rules, margin: float = 0.0) -> Plan:
    """margin: extra share above the legal threshold the plan should aim for (0.03 = 3 points)."""
    target = rules.threshold + max(0.0, margin)
    eligible = frozenset(rules.eligible) | frozenset(audit.agreements_on)
    candidates: list[Candidate] = []
    for l in audit.lines:
        if not _counts_against_floor(l):
            continue
        if l.origin_class == ELIGIBLE:  # eligible on a weak proxy: confirm, don't switch
            continue
        cat = registry.category(l.category)
        subs = []
        for s in registry.substitutes(l.category, eligible, exclude_ids={l.supplier_id} if l.supplier_id else set()):
            subs.append(Substitute(s.id, s.name, s.country, list(s.certifications), s.capacity,
                                   cat.requal_months + (1 if s.capacity == "tight" else 0), cat.eu_premium_pct,
                                   s.is_verified_manufacturer))
        c = Candidate(l.row, l.label, l.value, l.origin_class, l.country, l.category_label,
                      forced=l.origin_class == RESTRICTED, substitutes=subs)
        if subs:
            best = subs[0]
            c.pain = max(best.requal_months, 0.5) * (1 + best.premium_pct) * (
                TIGHT_CAPACITY_PENALTY if best.capacity == "tight" else 1.0)
            c.score = l.value / c.pain
        candidates.append(c)

    candidates.sort(key=lambda c: (not c.forced, not c.has_substitute, -c.score))
    confirmations = [l.row for l in audit.lines
                     if l.origin_class == UNKNOWN or (l.origin_class == ELIGIBLE and l.confidence not in (HIGH, MEDIUM))]

    # Fastest route to the threshold on the confirmed share, treating every unconfirmed origin as
    # non-eligible (worst case). Try the shortest requalification horizon first; within a horizon take
    # restricted and legal-review origins first, then the cheapest premium, then the largest value.
    usable = [c for c in candidates if c.has_substitute]
    forced = [c for c in usable if c.forced]
    horizons = sorted({c.substitutes[0].requal_months for c in usable})
    chosen: list[Candidate] = []
    for h in horizons or [0.0]:
        pool = [c for c in usable if not c.forced and c.substitutes[0].requal_months <= h]
        pool.sort(key=lambda c: (c.origin_class != REVIEW, c.substitutes[0].premium_pct, -c.value))
        pick, t, e = list(forced), audit.totals.total, audit.totals.confirmed
        for c in forced:
            t, e = t + c.value * c.substitutes[0].premium_pct, e + c.value * (1 + c.substitutes[0].premium_pct)
        for c in pool:
            if t and e / t >= target:
                break
            pick.append(c)
            t, e = t + c.value * c.substitutes[0].premium_pct, e + c.value * (1 + c.substitutes[0].premium_pct)
        chosen = pick
        if t and e / t >= target:
            break

    total, eligible_value = audit.totals.total, audit.totals.confirmed
    steps: list[PlanStep] = []
    added = 0.0
    for c in chosen:
        s = c.substitutes[0]
        extra = c.value * s.premium_pct
        total += extra
        eligible_value += c.value + extra
        added += extra
        label = c.label + (" (or confirm its origin first)" if c.origin_class == UNKNOWN else "")
        steps.append(PlanStep(c.row, label, f"{s.name} ({s.country}{'' if s.verified else ', unverified'})", round(extra, 2), s.requal_months,
                              eligible_value / total if total else 0.0))
    reaches = bool(total) and eligible_value / total >= target and not any(
        c.forced and not c.has_substitute for c in candidates)
    return Plan(
        target=target, candidates=candidates, confirmations=confirmations, steps=steps, reaches_threshold=reaches,
        added_cost=round(added, 2), longest_requal_months=max((s.requal_months for s in steps), default=0.0),
        no_substitute=[c.row for c in candidates if not c.has_substitute and c.origin_class != UNKNOWN],
    )


__all__ = ["build_plan", "Plan", "Candidate", "Substitute", "PlanStep",
           "NON_ELIGIBLE", "REVIEW", "AGREEMENT"]
