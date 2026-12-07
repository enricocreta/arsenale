"""Investor view of a firm: who owns it, who buys from it, whether demand is accelerating, and whether
it needs capital. Built for a minority growth investor screening defence SMEs.

Every judgement comes with the reasons behind it, in words, so an analyst can check each one. The
capital-need score only adds up signals that exist for the firm; with fewer than two it says so.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

OWNER_LABELS = {"family": "Family / founder", "holding": "Private holding", "fund": "Fund-backed",
                "no_control": "No majority owner", "corporate": "Part of a group", "foreign": "Foreign group",
                "state": "State", "unknown": "Owner unknown"}
NEED_LABELS = {"high": "High", "medium": "Medium", "low": "Low", "thin": "Not enough data"}
SIZE_BANDS = {"micro": (0, 5e6), "small": (5e6, 50e6), "mid": (50e6, 300e6), "large": (300e6, float("inf"))}
SIZE_LABELS = {"micro": "Under €5m", "small": "€5–50m", "mid": "€50–300m", "large": "Over €300m"}
# No majority owner: a listed small cap (Euronext Growth Milan) or a firm split among family members.
# Minority investors buy both; Azimut ASET's first deal, Mare Group, is a listed one.
FIT_OWNERS = {"family", "holding", "no_control"}
FIT_SIZE = (5e6, 300e6)

_STATE = re.compile(r"\b(REPUBBLICA|REPUBLIC|REPUBLIQUE|MINISTER|MINISTRY|GOVERNMENT|GOVERNO|STATE OF|ETAT FRAN|"
                    r"BUNDESREPUBLIK|CASSA DEPOSITI|COMUNE DI|REGIONE|PROVINCIA DI|SKARB PA)", re.I)
_PERSON = re.compile(r"^(MR|MRS|MS|DR|SIG|SIG\.RA)\.? |FAMIL|FAMIGLIA|FAMILY|RODZINNA|\bHEIRS\b|EREDI ", re.I)
_FUND = re.compile(r"\bFUND\b|\bFONDO\b|\bL\.?P\.?$|,\s*L\.?P\.?\b|\bSCSP\b|\bSICAV\b|\bRAIF\b|PRIVATE EQUITY|"
                   r"CAPITAL PARTNERS|\bLLP\b|COÖPERATIEF|COOPERATIEF|INVESTINDUSTRIAL|BAIN CAPITAL|\bCVC\b|\bKKR\b|"
                   r"CARLYLE|PERMIRA|\bEQT\b|ARDIAN|H\.I\.G\.|AURELIUS|\bSGR\b|CAPVEST|NORDIC CAPITAL|"
                   r"\bPARTNERS (I|II|III|IV|V|VI|VII|VIII|IX|X)\b|\bOEP\b|ADVENT|CINVEN|APAX|TRITON|TIKEHAU|"
                   r"\bPAI PARTNERS|CLESSIDRA|ALCEDO|ARGOS|21 INVEST|WISE EQUITY|XENON", re.I)
_HOLDING = re.compile(r"HOLDING|PARTECIPAZION|\bINVEST\b|INVESTMENTS?\b|FINANZIARIA|\bFIN\b|GESTIONI", re.I)

_IT_DEFENCE = re.compile(r"DIFES|ESERCITO|MARINA MILITARE|AERONAUTICA|CARABINIERI|BRIGATA|REGGIMENTO|STORMO|"
                         r"ARSENALE|REPARTO|C[O0]MANDO|CORAZZIERI|INTENDENZA|COMMISSARIATO|STATO MAGGIORE|"
                         r"SEGREDIFESA|TELEDIFE|NAVARM|ARMAEREO|TERRARM|RIFORNIMENTI|VELIVOLI|ACCADEMIA|"
                         r"SCUOLA SOTTUFFICIALI|MILITARE|STAZIONE ELICOTTERI|STAZIONE AEROMOBILI|AGENZIA INDUSTRIE|"
                         r"CENTRO SIMULAZIONE|GENIO|INTERFORZE|ARMAMENTI|DIREZIONE DEGLI ARMAMENTI", re.I)
_IT_INTERIOR = re.compile(r"POLIZIA|VIGILI DEL FUOCO|GUARDIA DI FINANZA|INTERNO|QUESTURA|PREFETTURA|"
                          r"PENITENZIARIA|CAPITANERIA|GUARDIA COSTIERA", re.I)
_MULTI = re.compile(r"\bNSPA\b|\bNATO\b|\bOCCAR\b|EUROPEAN DEFENCE AGENCY|\bNAHEMA\b|\bNETMA\b|EUROPEAN SPACE", re.I)


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _f(v) -> float | None:
    try:
        x = float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None
    return x if x == x else None


# ---------------------------------------------------------------- ownership
def ownership(f, operating: frozenset[str] = frozenset()) -> tuple[str, str, str]:
    """(kind, owner name, owner country). AIDA's Global Ultimate Owner first, GLEIF's parent as fallback.

    `operating` holds the normalised names of firms with filed revenue: a company owner that is not one of
    them, and not a fund or the state, is taken as a private holding (FINAMM RE S.R.L. above Tironi)."""
    fin = f.fin or {}
    name = (fin.get("guo_name") or "").strip()
    cc = (fin.get("guo_country") or "").strip().upper()
    typ = (fin.get("guo_type") or "").lower()
    if not name and f.parent_name:
        name, cc = f.parent_name, f.parent_country
    if not name:
        if f.parent_exception == "NATURAL_PERSONS":
            return "family", "", f.country
        if fin.get("shareholders"):
            holders = [s.split("|") for s in fin["shareholders"].split(";") if s]
            if holders and all(re.search(r"individu|famigl|person", (h[1] if len(h) > 1 else ""), re.I)
                               for h in holders):
                return "family", holders[0][0], f.country
        return "unknown", "", ""
    if typ:
        if re.search(r"individu|famigl|person|dipendent|manager", typ):
            kind = "family"
        elif re.search(r"propriet. stessa|self", typ):
            kind = "no_control"
        elif re.search(r"private equity|venture|hedge|fond[oi]|fund|trust|nominee|fiduciar", typ):
            kind = "fund"
        elif re.search(r"pubblic|stato|govern|autorit", typ):
            kind = "state"
        elif _norm(name) == _norm(f.name):
            kind = "no_control"
        elif _HOLDING.search(name) or "finanziaria" in typ or (operating and _norm(name) not in operating):
            kind = "holding"
        else:
            kind = "corporate"
    elif _STATE.search(name):
        kind = "state"
    elif _PERSON.search(name):
        kind = "family"
    elif _FUND.search(name):
        kind = "fund"
    elif _norm(name) == _norm(f.name) or _norm(name)[:12] == _norm(f.name)[:12]:
        kind = "no_control"
    elif _HOLDING.search(name) or (operating and _norm(name) not in operating):
        kind = "holding"
    else:
        kind = "corporate"
    if cc and f.country and cc != f.country and kind in ("corporate", "holding", "no_control", "family", "state"):
        kind = "foreign"
    return kind, name, cc


# ---------------------------------------------------------------- customers
def customer_group(buyer: str, buyer_country: str) -> str:
    cc = (buyer_country or "").upper()
    if _MULTI.search(buyer or ""):
        return "NATO / OCCAR / EU agencies"
    if cc == "IT" or not cc:
        if _IT_INTERIOR.search(buyer or ""):
            return "Italian police and interior"
        if _IT_DEFENCE.search(buyer or ""):
            return "Italian Ministry of Defence"
        return "Other Italian public buyers"
    return f"Public buyers in {cc}"


def customers(awards: list, since: str = "2024-01-01") -> dict:
    """Who pays: customer groups by awarded value (or by count when most awards publish no value)."""
    aw = [a for a in awards if a.date >= since]
    if not aw:
        return {"groups": [], "top_share": None, "n_buyers": 0, "top_office_share": None, "countries": [], "metric": "",
                "n": 0}
    by_value = sum(1 for a in aw if a.value_eur) >= len(aw) / 2
    w = (lambda a: a.value_eur or 0) if by_value else (lambda a: 1)  # noqa: E731
    tot = sum(w(a) for a in aw) or 1
    g: dict[str, float] = {}
    office: dict[str, float] = {}
    for a in aw:
        k = customer_group(a.buyer, getattr(a, "buyer_country", ""))
        g[k] = g.get(k, 0) + w(a)
        if a.buyer:
            office[_norm(a.buyer)] = office.get(_norm(a.buyer), 0) + w(a)
    groups = sorted(((k, v / tot) for k, v in g.items()), key=lambda x: -x[1])
    countries = sorted({(getattr(a, "buyer_country", "") or "IT").upper() for a in aw})
    return {"groups": groups, "top_share": groups[0][1], "n_buyers": len(office),
            "top_office_share": max(office.values()) / tot if office else None,
            "countries": countries, "metric": "value" if by_value else "count", "n": len(aw)}


# ---------------------------------------------------------------- momentum
def momentum(awards: list, as_of: date) -> dict:
    """Public awards in the last 12 months against the 12 before."""
    a1, a0 = (as_of - timedelta(days=365)).isoformat(), (as_of - timedelta(days=730)).isoformat()
    now = [a for a in awards if a1 < a.date <= as_of.isoformat()]
    prev = [a for a in awards if a0 < a.date <= a1]
    v1, v0 = sum(a.value_eur or 0 for a in now), sum(a.value_eur or 0 for a in prev)
    ratio = None
    if len(now) + len(prev) >= 3:
        if v1 and v0:
            ratio = v1 / v0
        elif prev:
            ratio = len(now) / len(prev)
    return {"n_12m": len(now), "n_prev": len(prev), "value_12m": v1, "value_prev": v0, "ratio": ratio}


# ---------------------------------------------------------------- financials
def financials(f) -> dict:
    fin, s = f.fin or {}, f.signals
    # growth and margin on the filed revenue series; s.revenue_eur may be production value from the annual
    # report (long contracts book work in progress, not revenue), which would inflate both
    rev = s.revenue_eur
    filed = _f(fin.get("revenue_eur")) or rev
    r1, r2 = _f(fin.get("revenue_y1_eur")), _f(fin.get("revenue_y2_eur"))
    growth = None
    if filed and r2 and r2 >= 1e6:
        growth, gyears = (filed / r2) ** 0.5 - 1, 2
    elif filed and r1 and r1 >= 1e6:
        growth, gyears = filed / r1 - 1, 1
    ebitda = _f(fin.get("ebitda_eur"))
    nd = _f(fin.get("net_debt_eur"))
    h, h1 = s.headcount, _f(fin.get("headcount_y1"))
    y = s.revenue_year
    series = [(y - i if y else None, r, e) for i, (r, e) in enumerate(
        [(filed, h), (r1, h1), (r2, _f(fin.get("headcount_y2")))]) if r or e]
    return {
        "series": series[::-1], "is_output": bool(rev and filed and rev > filed * 1.05),
        "revenue": rev, "year": s.revenue_year, "growth": growth, "growth_years": gyears if growth is not None else 0,
        "ebitda": ebitda, "margin": ebitda / filed if ebitda is not None and filed else None,
        "net_debt": nd, "leverage": nd / ebitda if nd is not None and ebitda and ebitda > 0 else None,
        "equity": _f(fin.get("equity_eur")), "headcount": h,
        "headcount_growth": h / h1 - 1 if h and h1 else None,
        "capex_ratio": s.capex_eur / rev if s.capex_eur is not None and rev else None,
        "province": fin.get("province") or "",
        "description": (fin.get("description") or "").replace("+â-Ç", "À").replace("+â-ê", "È").capitalize(),
        "ateco": fin.get("ateco") or "",
    }


def capex_medians(firms: list) -> dict[str, float]:
    """Median capex / revenue by segment, among firms that filed both (and overall, under '*')."""
    by: dict[str, list[float]] = {}
    for f in firms:
        r, c = f.signals.revenue_eur, f.signals.capex_eur
        if not r or r < 1e6 or c is None:
            continue
        x = min(c / r, 0.5)
        for seg in (f.segments[:1] or ()) + ("*",):
            by.setdefault(seg, []).append(x)
    return {k: statistics.median(v) for k, v in by.items() if len(v) >= (8 if k != "*" else 1)}


# ---------------------------------------------------------------- capital need
@dataclass
class Need:
    level: str                        # high | medium | low | thin
    score: int
    reasons: list[tuple[int, str]] = field(default_factory=list)   # (+2 .. -1, sentence)
    evidence: int = 0

    @property
    def label(self) -> str:
        return NEED_LABELS[self.level]


def capital_need(f, fin: dict, mom: dict, medians: dict[str, float]) -> Need:
    r: list[tuple[int, str]] = []
    ev = 0
    c = f.capacity
    src = "its annual report" if c and c.filing_status else "public contracts" if c and c.is_floor else "the estimate"
    st = c.status if c else "unknown"
    if st in ("saturated", "full"):
        r.append((2, f"More orders than capacity, per {src}")); ev += 1
    elif st == "tight":
        r.append((1, "Running close to capacity")); ev += 1
    elif st == "expanding":
        r.append((1, "Adding capacity: the expansion has to be paid for")); ev += 1
    elif st == "room":
        r.append((-1, f"Has spare capacity, per {src}")); ev += 1

    rev = fin["revenue"]
    book = f.signals.reported_backlog_eur or (f.backlog.backlog_eur if f.backlog else 0)
    if rev and book:
        yrs = book / rev
        floor = not f.signals.reported_backlog_eur
        if yrs >= 0.5 or not floor:
            ev += 1
        pre = "at least " if floor else ""
        if yrs >= 2:
            r.append((2, f"Order book {pre}{yrs:.1f} years of revenue"))
        elif yrs >= 1:
            r.append((1, f"Order book {pre}{yrs:.1f} years of revenue"))

    cr = fin["capex_ratio"]
    med = medians.get(f.segments[0]) if f.segments else None
    med = med if med is not None else medians.get("*")
    if cr is not None and med:
        ev += 1
        if cr < 0.5 * med:
            r.append((1, f"Capex {cr * 100:.1f}% of revenue, under half the {med * 100:.1f}% peer median"))
        elif cr > 2 * med:
            r.append((0, f"Already investing heavily: capex {cr * 100:.1f}% of revenue vs {med * 100:.1f}% peers"))

    if mom["ratio"] is not None:
        ev += 1
        if mom["ratio"] >= 1.5 and mom["n_12m"] >= 3:
            r.append((1, f"Public awards up {mom['ratio']:.1f}x on the previous 12 months"))
        elif mom["n_12m"] == 0:
            r.append((-1, f"No public awards in the last 12 months ({mom['n_prev']} the year before)"))
        elif mom["ratio"] <= 0.5:
            r.append((-1, f"Public awards down to {mom['ratio']:.1f}x of the previous 12 months"))

    if fin["growth"] is not None:
        ev += 1
        if fin["growth"] >= 0.15:
            r.append((1, f"Revenue growing {fin['growth'] * 100:.0f}% a year"))
    if fin["headcount_growth"] is not None and fin["headcount_growth"] >= 0.10:
        r.append((1, f"Headcount up {fin['headcount_growth'] * 100:.0f}% in a year"))
    if fin["leverage"] is not None:
        ev += 1
        if fin["leverage"] >= 3:
            lev = f"{fin['leverage']:.1f}x" if fin["leverage"] < 20 else "over 20x"
            r.append((1, f"Net debt {lev} EBITDA: little room to borrow for growth"))
    for x in f.report:
        if x.get("signal") == "order_drop":
            r.append((-1, "Annual report flags falling orders"))
            break

    score = sum(p for p, _ in r)
    level = "thin" if ev < 2 else "high" if score >= 4 else "medium" if score >= 2 else "low"
    r.sort(key=lambda x: -x[0])
    return Need(level, score, r, ev)


def risks(f, cust: dict, fin: dict, eligible: frozenset[str]) -> list[str]:
    out = []
    if f.control_country and f.control_country not in eligible:
        out.append(f"Controlled from {f.control_country}: SAFE restricts contractors controlled from outside the EU/EEA")
    elif f.parent_exception == "NON_PUBLIC":
        out.append("Parent withheld from GLEIF: check who controls it before counting it as European")
    if cust["top_office_share"] is not None and cust["top_office_share"] >= 0.6 and cust["n"] >= 3:
        out.append(f"{cust['top_office_share'] * 100:.0f}% of public awards ({cust['metric']}) from a single buying office")
    if fin["margin"] is not None and fin["margin"] < 0:
        out.append("Loss-making at EBITDA level")
    if f.report_verdict == "room":
        out.append("Annual report shows idle capacity (short-time work or falling orders)")
    return out


def profile(t, f, eligible: frozenset[str]) -> dict:
    fin = financials(f)
    aw = t.awards_of(f.id)
    cust = customers(aw)
    mom = momentum(aw, t.as_of)
    kind, owner, owner_cc = ownership(f, t.operating_names)
    need = capital_need(f, fin, mom, t.capex_medians)
    rev = fin["revenue"]
    fit = (kind in FIT_OWNERS and rev is not None and FIT_SIZE[0] <= rev <= FIT_SIZE[1]
           and not (f.control_country and f.control_country not in eligible))
    btb = mom["value_12m"] / rev if rev and mom["value_12m"] else None
    return {"fin": fin, "cust": cust, "mom": mom, "owner_kind": kind, "owner": owner, "owner_cc": owner_cc,
            "need": need, "fit": fit, "book_to_bill": btb, "risks": risks(f, cust, fin, eligible),
            "size": next((k for k, (lo, hi) in SIZE_BANDS.items() if rev is not None and lo <= rev < hi), "")}
