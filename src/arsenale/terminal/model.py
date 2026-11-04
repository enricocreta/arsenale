"""Capacity and stress models for one firm. Plain Python: the web app, the Excel export and the
pipelines all call these, so every screen shows the same number.

Capacity (same formulas as pipelines/capacity_model.py):
  capacity_now  = revenue / utilization
  committed_12m = reported backlog x burn rate, or public contracts due in 12 months (a floor)
  capacity_12m  = capacity_now + growth capex x asset turnover + hiring ramp + announced plants
  saturation    = committed_12m / capacity

Stress (same as pipelines/geo_stress.py): a block on some countries removes their share of each
critical input; alternatives ramp in linearly over `replace_months` up to `replace_ceiling`; stock
covers the gap for `stock_months`; output each month = the scarcest input.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

DEFAULTS = {"utilization": 0.80, "maintenance_capex": 0.03, "asset_turnover": 1.5, "hire_productivity": 0.5,
            "reported_horizon": 2.5}
RELIABLE_SCHEDULE = 0.5
MIN_PUBLIC_SHARE = 0.10   # public backlog must be at least 10% of the reported backlog to set its burn rate
IMPLAUSIBLE = 1.5   # public contracts due in 12 months above 1.5x capacity: treat as a data problem   # share of public backlog with dated delivery needed to trust its burn rate


@dataclass
class Signals:
    """Inputs per firm. Revenue, headcount, capex come from filed accounts (AIDA); the rest by hand."""
    revenue_eur: float | None = None
    revenue_year: int | None = None
    headcount: float | None = None
    capex_eur: float | None = None
    open_production_roles: float | None = None
    reported_backlog_eur: float | None = None
    announced_capacity_eur: float | None = None
    announced_capacity_date: date | None = None
    source: str = ""


@dataclass
class Backlog:
    """Public-contract backlog from ANAC (Italy)."""
    backlog_eur: float = 0.0
    committed_12m_eur: float = 0.0
    high_conf_pct: float = 0.0          # share of backlog whose delivery dates are reliable
    defense_pct: float | None = None
    active_contracts: int = 0


@dataclass
class Capacity:
    revenue_eur: float | None
    capacity_now_eur: float | None
    committed_12m_eur: float
    demand_source: str                  # reported_backlog | public_contracts_floor | none
    burn_rate: float | None
    burn_source: str
    saturation: float | None
    spare_eur: float | None
    capex_add_eur: float
    hire_add_eur: float
    plant_add_eur: float
    capacity_12m_eur: float | None
    saturation_12m: float | None
    confidence: str                     # high | medium | low | no_revenue
    is_floor: bool                      # committed demand is public contracts only: real demand is higher
    filing_status: str = ""             # full | room | expanding, read from the firm's own annual report

    @property
    def status(self) -> str:
        """Plain-language capacity status used for filtering.

        What the firm says in its own management report beats an estimate from public contracts."""
        if self.filing_status in ("full", "room", "expanding"):
            return self.filing_status
        if self.saturation is None:
            return "unknown"
        if self.is_floor and self.saturation > IMPLAUSIBLE:
            return "check"              # public contracts alone exceed capacity by far: framework
                                        # ceilings or misreported values, not real saturation
        s = max(self.saturation, self.saturation_12m or 0) if not self.is_floor else self.saturation
        if self.is_floor and s < 0.85:
            return "unknown"            # a floor below 85% says nothing about spare room
        if s >= 1.0:
            return "saturated"
        if s >= 0.85:
            return "tight"
        return "room"

    def to_dict(self) -> dict:
        return asdict(self) | {"status": self.status}


def capacity(sig: Signals, bl: Backlog | None, as_of: date, p: dict | None = None) -> Capacity:
    p = DEFAULTS | (p or {})
    bl = bl or Backlog()
    rev = sig.revenue_eur
    use_reported = bool(sig.reported_backlog_eur and sig.reported_backlog_eur > 0)
    if use_reported:
        public_rate = bl.committed_12m_eur / bl.backlog_eur if bl.backlog_eur > 0 else None
        # the public delivery schedule says how fast the whole book burns only when public contracts are a
        # real part of it: five small contracts can't set the pace of a EUR 757m backlog (RWM, 2025)
        representative = bl.backlog_eur >= MIN_PUBLIC_SHARE * sig.reported_backlog_eur
        if public_rate is not None and bl.high_conf_pct >= RELIABLE_SCHEDULE and representative:
            burn, burn_src = public_rate, "public_schedule"
        else:
            # above 100% means the book can't be delivered within the horizon at current capacity
            # (Orizzonte 2025: 5 years of orders -> ~160%). That is the signal, not an error.
            burn, burn_src = 1 / p["reported_horizon"], "horizon"
        committed, source = sig.reported_backlog_eur * burn, "reported_backlog"
    else:
        burn, burn_src = None, ""
        committed = bl.committed_12m_eur
        source = "public_contracts_floor" if bl.backlog_eur > 0 else "none"

    if not rev:
        return Capacity(None, None, committed, source, burn, burn_src, None, None, 0, 0, 0, None, None,
                        "no_revenue", not use_reported)

    cap_now = rev / p["utilization"]
    capex_add = max(0.0, (sig.capex_eur or 0) - p["maintenance_capex"] * rev) * p["asset_turnover"] \
        if sig.capex_eur is not None else 0.0
    hire_add = (sig.open_production_roles / sig.headcount * cap_now * p["hire_productivity"]) \
        if sig.open_production_roles and sig.headcount else 0.0
    plant_add = 0.0
    if sig.announced_capacity_eur and sig.announced_capacity_date:
        d = sig.announced_capacity_date
        limit = date(as_of.year + 1, as_of.month, min(as_of.day, 28))
        if d <= limit:
            plant_add = sig.announced_capacity_eur
    cap_12 = cap_now + capex_add + hire_add + plant_add

    missing = sum(x is None for x in (sig.capex_eur, sig.open_production_roles, sig.headcount))
    if use_reported and missing == 0:
        conf = "high"
    elif use_reported or (bl.high_conf_pct >= 0.5 and missing <= 1):
        conf = "medium"
    else:
        conf = "low"
    return Capacity(rev, cap_now, committed, source, burn, burn_src, committed / cap_now, cap_now - committed,
                    capex_add, hire_add, plant_add, cap_12, committed / cap_12, conf, not use_reported)


# ---------------------------------------------------------------- stress
@dataclass
class InputCategory:
    id: str
    label: str
    replace_months: float
    replace_ceiling: float
    stock_months: float
    direct: dict[str, float] = field(default_factory=dict)       # origin -> share of Italy's imports
    lookthrough: dict[str, float] = field(default_factory=dict)  # intra-EU flows traced to extra-EU origin
    labels: dict[str, str] = field(default_factory=dict)
    year: int | None = None


@dataclass
class Exposure:
    category: str
    stock_months: float | None = None
    origin_override: dict[str, float] | None = None   # the firm's own origin mix, when known
    source: str = "inferred"                           # inferred | client | analyst


@dataclass
class StressResult:
    output: list[float]
    worst_output: float
    worst_month: int
    months_impaired: int
    binding_input: str
    unmet_due_to_shock_eur: float | None
    inputs: list[dict]


def simulate(exposures: list[Exposure], cats: dict[str, InputCategory], blocked: set[str], duration: int,
             cap: Capacity | None = None, lookthrough: bool = True, stock_mult: float = 1.0,
             months: int = 12) -> StressResult:
    paths: dict[str, list[float]] = {}
    detail = []
    for e in exposures:
        c = cats.get(e.category)
        if not c:
            continue
        mix = e.origin_override or (c.lookthrough if lookthrough else c.direct)
        lost = sum(v for k, v in mix.items() if k in blocked)
        stock = (e.stock_months if e.stock_months is not None else c.stock_months) * stock_mult
        inv, path = stock, []
        for t in range(1, months + 1):
            ramp = min(1.0, (t - 1) / c.replace_months) if c.replace_months > 0 else 1.0
            avail = 1.0 if t > duration else 1.0 - lost * (1.0 - c.replace_ceiling * ramp)
            draw = min(inv, 1.0 - avail)
            inv -= draw
            path.append(avail + draw)
        paths[e.category] = path
        detail.append({"category": e.category, "label": c.label, "blocked_share": lost, "stock_months": stock,
                       "worst": min(path), "source": e.source, "own_mix": e.origin_override is not None})
    output = [min((p[t] for p in paths.values()), default=1.0) for t in range(months)]
    worst = min(range(months), key=lambda t: output[t])
    binding = min(paths, key=lambda k: paths[k][worst]) if paths and output[worst] < 0.999 else ""
    unmet = None
    if cap and cap.capacity_now_eur:
        cap12 = cap.capacity_12m_eur or cap.capacity_now_eur
        demand_m = cap.committed_12m_eur / 12
        base = shock = 0.0
        for t in range(months):
            cap_m = (cap.capacity_now_eur + (cap12 - cap.capacity_now_eur) * (t + 1) / 12) / 12
            base += max(0.0, demand_m - cap_m)
            shock += max(0.0, demand_m - cap_m * output[t])
        unmet = shock - base
    return StressResult(output, output[worst], worst + 1, sum(o < 0.999 for o in output),
                        cats[binding].label if binding else "", unmet, detail)
