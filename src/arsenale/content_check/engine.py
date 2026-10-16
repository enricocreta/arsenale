"""Content Check engine: resolve where each component comes from and compute the SAFE content share."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from ..registry import Registry, Supplier
from ..rules import (AGREEMENT, ELIGIBLE, NON_ELIGIBLE, RESTRICTED, REVIEW, UNKNOWN, Rules,
                     normalize_country)
from .bom import BomLine, ParsedBom

# How sure we are about a line's country of origin
HIGH, MEDIUM, LOW, NONE = "high", "medium", "low", "none"


@dataclass
class ResolvedLine:
    row: int
    label: str
    part_number: str
    supplier: str
    manufacturer: str
    value: float
    category: str
    category_label: str
    country: str | None
    origin_class: str
    origin_source: str        # declared | manufacturer_registry | supplier_registry | supplier_country | none
    confidence: str
    supplier_id: str | None
    note: str = ""
    question: str = ""        # what to ask the client, if anything
    flags: list[str] = field(default_factory=list)

    @property
    def counts_confirmed(self) -> bool:
        return self.origin_class == ELIGIBLE and self.confidence in (HIGH, MEDIUM)

    @property
    def counts_likely(self) -> bool:
        return self.origin_class == ELIGIBLE

    @property
    def could_count(self) -> bool:
        return self.origin_class in (ELIGIBLE, UNKNOWN)


@dataclass
class Totals:
    total: float
    confirmed: float      # eligible origin with high or medium confidence
    likely: float         # plus eligible origins resting on a weak proxy
    best_case: float      # plus every unknown turning out eligible
    by_class: dict[str, float]

    def share(self, v: float) -> float:
        return v / self.total if self.total else 0.0


@dataclass
class AuditResult:
    product: str
    rules_name: str
    rules_version: str
    threshold: float
    agreements_on: list[str]
    lines: list[ResolvedLine]
    totals: Totals
    status: str            # pass | at_risk | fail
    status_reason: str
    restricted: list[int]  # rows
    review: list[int]
    questions: list[int]
    warnings: list[str]
    registry_source: str
    column_mapping: dict[str, str]

    def to_dict(self) -> dict:
        d = asdict(self)
        d["shares"] = {k: self.totals.share(getattr(self.totals, k)) for k in ("confirmed", "likely", "best_case")}
        d["gap_to_threshold"] = max(0.0, self.threshold * self.totals.total - self.totals.confirmed)
        return d


def _resolve_category(line: BomLine, registry: Registry, *suppliers: Supplier | None) -> str:
    raw = (line.category or "").strip().lower()
    if raw:
        for cid, c in registry.categories.items():
            if raw in (cid, c.label.lower()) or re.sub(r"[^a-z]", "", raw) == re.sub(r"[^a-z]", "", cid):
                return cid
    for s in suppliers:
        if s and s.categories:
            return s.categories[0]
    return "other"


def resolve_line(line: BomLine, registry: Registry, rules: Rules, agreements_on: frozenset[str]) -> ResolvedLine:
    sup_match = registry.match(line.supplier, line.supplier_vat) if (line.supplier or line.supplier_vat) else None
    man_match = registry.match(line.manufacturer) if line.manufacturer else None
    sup = sup_match.supplier if sup_match and sup_match.confident else None
    man = man_match.supplier if man_match and man_match.confident else None
    distributor = bool((sup and sup.is_distributor) or (not sup and registry.looks_like_distributor(line.supplier)))

    declared = normalize_country(line.origin)
    country, source, conf, note, question = None, "none", NONE, "", ""
    flags: list[str] = []

    if declared:
        country, source, conf = declared, "declared", HIGH
        note = "Origin declared in the bill of materials; keep the supplier's origin declaration on file."
        if man and man.country != declared:
            flags.append("conflict")
            note = (f"Declared origin {declared}, but the registry places manufacturer {man.name} in {man.country}. "
                    "Check which plant makes this part.")
    elif line.origin and not declared:
        question = f"Origin written as '{line.origin}': which country is that?"
    if not country and man:
        country, source = man.country, "manufacturer_registry"
        conf = HIGH if man_match.method == "vat" else MEDIUM
        note = f"Manufacturer {man.name} found in the registry ({man.country})."
    if not country and sup and sup.is_verified_manufacturer:
        country, source = sup.country, "supplier_registry"
        conf = MEDIUM
        note = f"Supplier {sup.name} is a manufacturer in the registry ({sup.country}); assumes it makes the part in-house."
    elif not country and sup and not sup.is_distributor:
        # found in public procurement records: we know where the firm is, not that it makes this part
        country, source, conf = sup.country, "supplier_public_record", LOW
        note = (f"Supplier {sup.name} ({sup.country}) appears in public defence procurement records"
                + (f" ({sup.evidence})" if sup.evidence else "") + "; whether it manufactures this part is not verified.")
        question = question or f"Does {sup.name} manufacture this part itself, and in which plant?"
        flags.append("weak_origin")
    if not country and not distributor and normalize_country(line.supplier_country):
        country, source, conf = normalize_country(line.supplier_country), "supplier_country", LOW
        note = "Only the supplier's country is known; a supplier's country is not the part's origin."
        question = question or f"Confirm where {line.supplier or 'the supplier'} manufactures this part."
        flags.append("weak_origin")
    if not country:
        if distributor:
            who = sup.name if sup else line.supplier
            question = question or (f"Bought through distributor {who}: who manufactures this part, and in which "
                                    "country?")
            flags.append("distributor")
        elif line.manufacturer and not man:
            question = question or f"Where does {line.manufacturer} make this part?"
        elif line.supplier and not sup:
            question = question or (f"Supplier '{line.supplier}' is not in the registry: where is this part "
                                    "manufactured?")
            if sup_match and sup_match.candidates:
                note = "Closest registry names: " + ", ".join(f"{n} ({s:.0f})" for n, s in sup_match.candidates)
        else:
            question = question or "No supplier or origin given: where is this part manufactured?"

    oclass = rules.classify(country, agreements_on)
    if oclass in (RESTRICTED, REVIEW, AGREEMENT):
        note = (note + " " if note else "") + rules.note(country)

    who = man if source == "manufacturer_registry" else sup if source.startswith("supplier_") else None
    ctrl = who.control_country if who else None
    if ctrl and rules.classify(ctrl, agreements_on) != ELIGIBLE:
        flags.append("foreign_control")
        parent = who.parent_name or "its owner"
        note = (note + " " if note else "") + (
            f"{who.name} is controlled from {ctrl} ({parent}): check SAFE's conditions on control by "
            "non-eligible countries before counting this supplier.")

    cat = _resolve_category(line, registry, man, sup)
    return ResolvedLine(
        row=line.row, label=line.label, part_number=line.part_number, supplier=line.supplier,
        manufacturer=line.manufacturer, value=round(line.extended_cost, 2), category=cat,
        category_label=registry.category(cat).label, country=country, origin_class=oclass, origin_source=source,
        confidence=conf, supplier_id=(man or sup).id if (man or sup) else None, note=note.strip(),
        question=question, flags=flags,
    )


def totals_of(lines: list[ResolvedLine]) -> Totals:
    by_class: dict[str, float] = {}
    for l in lines:
        by_class[l.origin_class] = by_class.get(l.origin_class, 0.0) + l.value
    return Totals(
        total=sum(l.value for l in lines),
        confirmed=sum(l.value for l in lines if l.counts_confirmed),
        likely=sum(l.value for l in lines if l.counts_likely),
        best_case=sum(l.value for l in lines if l.could_count),
        by_class=by_class,
    )


def judge(t: Totals, threshold: float, restricted: bool) -> tuple[str, str]:
    c, l, b = (t.share(x) for x in (t.confirmed, t.likely, t.best_case))
    pct = lambda x: f"{x * 100:.1f}%"
    if restricted:
        return "fail", "A component comes from a restricted origin: the product is ineligible until it is replaced."
    if c >= threshold:
        return "pass", f"Confirmed European content {pct(c)} meets the {pct(threshold)} threshold."
    if b < threshold:
        return "fail", (f"Even if every unknown origin turns out European, content reaches only {pct(b)}: "
                        "components must be replaced.")
    if l >= threshold:
        return "at_risk", (f"Likely {pct(l)}, but only {pct(c)} is confirmed: the pass rests on origins still to "
                           "be confirmed.")
    return "at_risk", (f"Confirmed {pct(c)}, best case {pct(b)}: the result depends on the unknown origins and "
                       "probably needs replacements.")


def run_audit(bom: ParsedBom, registry: Registry, rules: Rules, product: str = "",
              agreements_on: frozenset[str] = frozenset()) -> AuditResult:
    on = frozenset(c.upper() for c in agreements_on if c.upper() in rules.agreement)
    lines = [resolve_line(l, registry, rules, on) for l in bom.lines]
    t = totals_of(lines)
    restricted = [l.row for l in lines if l.origin_class == RESTRICTED]
    status, reason = judge(t, rules.threshold, bool(restricted))
    warnings = list(bom.warnings)
    if any(l.origin_class == AGREEMENT for l in lines):
        warnings.append("Some parts come from countries whose SAFE participation depends on an agreement; they "
                        "count against the threshold until switched on.")
    return AuditResult(
        product=product or "Untitled product", rules_name=rules.name, rules_version=rules.version,
        threshold=rules.threshold, agreements_on=sorted(on), lines=lines, totals=t, status=status,
        status_reason=reason, restricted=restricted,
        review=[l.row for l in lines if l.origin_class == REVIEW],
        questions=[l.row for l in lines if l.question], warnings=warnings, registry_source=registry.source,
        column_mapping=bom.mapping,
    )


ORIGIN_LABELS = {
    ELIGIBLE: "EU / eligible", AGREEMENT: "Agreement needed", NON_ELIGIBLE: "Non-EU",
    REVIEW: "Legal review", RESTRICTED: "Restricted", UNKNOWN: "Unknown",
}
