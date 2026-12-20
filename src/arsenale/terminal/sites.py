"""Sites: which Italian land could take a new defence plant, and who needs one.

Candidate sites and their measured layers come from data/terminal/sites.csv, built from open data by
pipelines/sites/build_sites.py. Without it the screen runs on sites_SAMPLE.csv, which is fictional.
Plant profiles (rules/sites.toml) say what each kind of plant needs; every limit in them is a
screening assumption.

The screen scores land. It never lists existing defence plants or military bases as sites, and it
says nothing about how to protect or attack one.
"""
from __future__ import annotations

import csv
import re
import tomllib
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PROFILES = Path(__file__).resolve().parents[3] / "rules" / "sites.toml"
SAMPLE_FILE = "sites_SAMPLE.csv"
REAL_FILE = "sites.csv"

FLOOD_RANK = {"none": 0, "P1": 1, "P2": 2, "P3": 3}

# name: (label, unit, hard direction). "min" = the value must be at least the limit.
CRITERIA: dict[str, tuple[str, str, str]] = {
    "area_ha": ("Usable area", "ha", "min"),
    "residential_m": ("Distance from homes", "m", "min"),
    "natura2000_m": ("Distance from Natura 2000", "m", "min"),
    "flood": ("Flood hazard", "", "max"),
    "seismic_zone": ("Seismic zone", "", "min"),
    "substation_km": ("Substation, 132 kV+", "km", "max"),
    "rail_km": ("Railway", "km", "max"),
    "motorway_km": ("Motorway junction", "km", "max"),
    "water_km": ("River or canal", "km", "max"),
    "cluster": ("Defence suppliers in the region", "firms", "min"),
}
ORIGIN_LABELS = {"brownfield": "Brownfield", "industrial": "Industrial zone", "dismissed_military": "Former military",
                 "manual": "Added by hand"}
VERDICT_LABELS = {"shortlist": "Shortlist", "possible": "Possible", "check": "Check data", "excluded": "Excluded"}
VERDICT_ORDER = {"shortlist": 0, "possible": 1, "check": 2, "excluded": 3}
NEEDS_ROOM = ("saturated", "full", "tight")


# ---------------------------------------------------------------- Italian provinces and regions
_REGIONS = {
    "Piemonte": "Torino TO, Vercelli VC, Novara NO, Cuneo CN, Asti AT, Alessandria AL, Biella BI, Verbano-Cusio-Ossola VB",
    "Valle d'Aosta": "Aosta AO",
    "Lombardia": "Varese VA, Como CO, Sondrio SO, Milano MI, Bergamo BG, Brescia BS, Pavia PV, Cremona CR, Mantova MN, "
                 "Lecco LC, Lodi LO, Monza e della Brianza MB, Monza e Brianza MB",
    "Trentino-Alto Adige": "Bolzano BZ, Bolzano/Bozen BZ, Trento TN",
    "Veneto": "Verona VR, Vicenza VI, Belluno BL, Treviso TV, Venezia VE, Padova PD, Rovigo RO",
    "Friuli-Venezia Giulia": "Udine UD, Gorizia GO, Trieste TS, Pordenone PN",
    "Liguria": "Imperia IM, Savona SV, Genova GE, La Spezia SP",
    "Emilia-Romagna": "Piacenza PC, Parma PR, Reggio nell'Emilia RE, Reggio Emilia RE, Modena MO, Bologna BO, Ferrara FE, "
                      "Ravenna RA, Forlì-Cesena FC, Rimini RN",
    "Toscana": "Massa-Carrara MS, Lucca LU, Pistoia PT, Firenze FI, Livorno LI, Pisa PI, Arezzo AR, Siena SI, Grosseto GR, "
               "Prato PO",
    "Umbria": "Perugia PG, Terni TR",
    "Marche": "Pesaro e Urbino PU, Pesaro-Urbino PU, Ancona AN, Macerata MC, Ascoli Piceno AP, Fermo FM",
    "Lazio": "Viterbo VT, Rieti RI, Roma RM, Latina LT, Frosinone FR",
    "Abruzzo": "L'Aquila AQ, Teramo TE, Pescara PE, Chieti CH",
    "Molise": "Campobasso CB, Isernia IS",
    "Campania": "Caserta CE, Benevento BN, Napoli NA, Avellino AV, Salerno SA",
    "Puglia": "Foggia FG, Bari BA, Taranto TA, Brindisi BR, Lecce LE, Barletta-Andria-Trani BT",
    "Basilicata": "Potenza PZ, Matera MT",
    "Calabria": "Cosenza CS, Catanzaro CZ, Reggio di Calabria RC, Reggio Calabria RC, Crotone KR, Vibo Valentia VV",
    "Sicilia": "Trapani TP, Palermo PA, Messina ME, Agrigento AG, Caltanissetta CL, Enna EN, Catania CT, Ragusa RG, "
               "Siracusa SR",
    "Sardegna": "Sassari SS, Nuoro NU, Cagliari CA, Oristano OR, Sud Sardegna SU, Olbia-Tempio OT, Ogliastra OG, "
                "Medio Campidano VS, Carbonia-Iglesias CI, Gallura Nord-Est Sardegna SS, Sulcis Iglesiente SU",
}


def key(s: str | None) -> str:
    """Comparable form of a place name: no accents, no case, letters only, first name of a bilingual pair."""
    s = unicodedata.normalize("NFKD", (s or "").split("/")[0]).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", s.lower())


PROVINCE_REGION: dict[str, str] = {}
for _reg, _provs in _REGIONS.items():
    for _p in _provs.split(", "):
        _name, _sigla = _p.rsplit(" ", 1)
        PROVINCE_REGION[key(_name)] = _reg
        PROVINCE_REGION.setdefault(key(_sigla), _reg)
REGION_NAMES = {key(r): r for r in _REGIONS} | {"friuliveneziagiulia": "Friuli-Venezia Giulia",
                                                "emiliaromagna": "Emilia-Romagna"}


def region_of_province(province: str | None) -> str:
    k = key(province)
    return PROVINCE_REGION.get(k) or REGION_NAMES.get(k, "")   # Aosta is filed under its region's name


def canonical_region(region: str | None) -> str:
    return REGION_NAMES.get(key(region), (region or "").strip())


# ---------------------------------------------------------------- data
def _num(v) -> float | None:
    try:
        x = float(str(v).replace(",", ".")) if v not in (None, "") else None
    except ValueError:
        return None
    return x if x == x else None


@dataclass
class Site:
    id: str
    name: str
    region: str
    province: str
    comune: str
    lat: float | None
    lon: float | None
    origin: str
    ref: str
    area_ha: float | None
    residential_m: float | None
    natura2000_m: float | None
    flood: str                      # none, P1, P2, P3; "" = not checked
    seismic_zone: float | None
    substation_km: float | None
    substation_kv: float | None
    rail_km: float | None
    motorway_km: float | None
    water_km: float | None
    note: str = ""
    sample: bool = False

    def value(self, name: str):
        if name == "flood":
            return FLOOD_RANK.get(self.flood) if self.flood else None
        return getattr(self, name, None)

    @property
    def osm_url(self) -> str:
        if self.ref.startswith(("way/", "relation/", "node/")):
            return f"https://www.openstreetmap.org/{self.ref}"
        if self.lat is not None and self.lon is not None:
            return f"https://www.openstreetmap.org/?mlat={self.lat:.5f}&mlon={self.lon:.5f}#map=14/{self.lat:.5f}/{self.lon:.5f}"
        return ""


def load_sites(terminal_dir: Path) -> tuple[list[Site], bool]:
    """Real sites when the pipeline has built them, else the fictional sample. Returns (sites, is_sample)."""
    real = terminal_dir / REAL_FILE
    path, sample = (real, False) if real.exists() else (terminal_dir / SAMPLE_FILE, True)
    if not path.exists():
        return [], True
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for r in rows:
        flood = (r.get("flood") or "").strip()
        flood = flood.upper() if flood.upper() in FLOOD_RANK else ("none" if flood.lower() == "none" else "")
        out.append(Site(
            id=r["id"], name=r.get("name") or r["id"], region=canonical_region(r.get("region")),
            province=(r.get("province") or "").strip(), comune=(r.get("comune") or "").strip(),
            lat=_num(r.get("lat")), lon=_num(r.get("lon")), origin=(r.get("origin") or "manual").strip(),
            ref=(r.get("ref") or "").strip(), area_ha=_num(r.get("area_ha")), residential_m=_num(r.get("residential_m")),
            natura2000_m=_num(r.get("natura2000_m")), flood=flood, seismic_zone=_num(r.get("seismic_zone")),
            substation_km=_num(r.get("substation_km")), substation_kv=_num(r.get("substation_kv")),
            rail_km=_num(r.get("rail_km")), motorway_km=_num(r.get("motorway_km")), water_km=_num(r.get("water_km")),
            note=(r.get("note") or "").strip(), sample=sample))
    return out, sample


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    segments: tuple[str, ...]
    summary: str
    hard: dict[str, float | str]
    soft: dict[str, tuple[float, float, float]]


def load_profiles(path: str | Path | None = None) -> tuple[dict[str, Profile], float]:
    data = tomllib.loads(Path(path or DEFAULT_PROFILES).read_text(encoding="utf-8"))
    out = {}
    for pid, p in data["profiles"].items():
        hard = {}
        for k, v in p.get("hard", {}).items():
            if k not in CRITERIA:
                raise ValueError(f"profile {pid}: unknown hard limit {k!r}")
            hard[k] = FLOOD_RANK[v] if k == "flood" else float(v)
        soft = {}
        for k, v in p.get("soft", {}).items():
            if k not in CRITERIA or len(v) != 3:
                raise ValueError(f"profile {pid}: soft criterion {k!r} must be one of {list(CRITERIA)} as [weight, good, bad]")
            soft[k] = (float(v[0]), float(v[1]), float(v[2]))
        out[pid] = Profile(pid, p["label"], tuple(p.get("segments", [])), p.get("summary", ""), hard, soft)
    return out, float(data.get("shortlist", 70))


# ---------------------------------------------------------------- scoring
def utility(v: float | None, good: float, bad: float) -> float:
    if v is None:
        return 0.0
    if good == bad:
        return 1.0 if v >= good else 0.0
    return max(0.0, min(1.0, (v - bad) / (good - bad)))


def fmt(name: str, v) -> str:
    """A criterion's value as people read it."""
    if v is None:
        return "not known"
    if name == "flood":
        return {0: "outside hazard zones", 1: "P1 (low)", 2: "P2 (medium)", 3: "P3 (high)"}[int(v)]
    if name == "seismic_zone":
        return f"zone {int(v)}"
    unit = CRITERIA[name][1]
    if unit == "m":
        return "inside" if name == "natura2000_m" and v <= 0 else f"{v:,.0f} m"
    if unit == "km" or unit == "ha":
        return f"{v:,.1f} {unit}" if v < 10 else f"{v:,.0f} {unit}"
    if name == "cluster":
        return f"{v:,.0f} firm{'s' if v != 1 else ''}"
    return f"{v:,.0f} {unit}".strip()


def limits(profile: Profile) -> list[str]:
    """A profile's hard limits in words, e.g. 'usable area ≥ 40 ha'."""
    out = []
    for name, lim in profile.hard.items():
        label, _, direction = CRITERIA[name]
        out.append(f"{label[0].lower()}{label[1:]} {'≥' if direction == 'min' else '≤'} {fmt(name, lim)}")
    return out


@dataclass
class Check:
    name: str
    label: str
    value: object
    shown: str
    limit: str = ""
    verdict: str = ""        # pass, fail, unknown (hard limits only)
    weight: float = 0.0
    utility: float | None = None


@dataclass
class Score:
    site: Site
    profile: Profile
    verdict: str
    score: float                       # 0-100 over the soft criteria; unknowns count as 0
    hard: list[Check]
    soft: list[Check]
    cluster: int
    known: int = 0                     # soft criteria with a value
    reasons: list[str] = field(default_factory=list)   # why excluded, or what to check

    @property
    def weakest(self) -> Check | None:
        """The soft criterion that costs the most points: where the site is weakest for this plant."""
        lost = [(c.weight * (1 - (c.utility or 0)), c) for c in self.soft]
        lost = [x for x in lost if x[0] > 0]
        return max(lost, key=lambda x: x[0])[1] if lost else None

    @property
    def headline(self) -> str:
        if self.reasons:
            return self.reasons[0]
        w = self.weakest
        return f"Weakest: {w.label[0].lower()}{w.label[1:]}, {w.shown}" if w else "Strong on every criterion"


def score(site: Site, profile: Profile, cluster: int, shortlist: float = 70) -> Score:
    hard, soft, reasons, unknown = [], [], [], []
    for name, lim in profile.hard.items():
        label, _, direction = CRITERIA[name]
        v = cluster if name == "cluster" else site.value(name)
        if v is None:
            verdict = "unknown"
            unknown.append(f"{label} not checked")
        else:
            ok = v >= lim if direction == "min" else v <= lim
            verdict = "pass" if ok else "fail"
            if not ok:
                reasons.append(f"{label}: {fmt(name, v)}, needs {'at least' if direction == 'min' else 'at most'} "
                               f"{fmt(name, lim)}")
        hard.append(Check(name, label, v, fmt(name, v),
                          f"{'≥' if direction == 'min' else '≤'} {fmt(name, lim)}", verdict))
    total_w = sum(w for w, _, _ in profile.soft.values()) or 1
    pts, known = 0.0, 0
    for name, (w, good, bad) in profile.soft.items():
        v = cluster if name == "cluster" else site.value(name)
        u = utility(v, good, bad) if v is not None else None
        known += v is not None
        pts += w * (u or 0)
        soft.append(Check(name, CRITERIA[name][0], v, fmt(name, v), f"best at {fmt(name, good)}", weight=w, utility=u))
    s = round(100 * pts / total_w, 1)
    if reasons:
        verdict = "excluded"
    elif unknown:
        verdict, reasons = "check", unknown
    else:
        verdict = "shortlist" if s >= shortlist else "possible"
    return Score(site, profile, verdict, s, hard, soft, cluster, known, reasons)


# ---------------------------------------------------------------- the screen
class Sites:
    """Sites scored against plant profiles, joined with the terminal's firms by region."""

    def __init__(self, sites: list[Site], profiles: dict[str, Profile], firms: list, shortlist: float = 70,
                 sample: bool = False):
        self.sites, self.profiles, self.shortlist, self.sample = sites, profiles, shortlist, sample
        self.by_id = {s.id: s for s in sites}
        self.firms_by_region: dict[str, list] = {}
        for f in firms:
            if f.country != "IT" or f.role == "distributor":
                continue
            reg = region_of_province((f.fin or {}).get("province"))
            if reg:
                self.firms_by_region.setdefault(reg, []).append(f)

    def suppliers(self, region: str, profile: Profile) -> list:
        """Firms in the region selling in the profile's segments: the local supplier and labour base."""
        return [f for f in self.firms_by_region.get(region, []) if set(f.segments) & set(profile.segments)]

    def cluster(self, region: str, profile: Profile) -> int:
        return len(self.suppliers(region, profile))

    def needs_room(self, profile: Profile, region: str = "") -> list:
        """Italian firms in the profile's segments with no room left: the buyers of a new site."""
        pool = self.firms_by_region.get(region, []) if region else [f for v in self.firms_by_region.values() for f in v]
        out = [f for f in pool if set(f.segments) & set(profile.segments)
               and ((f.capacity and f.capacity.status in NEEDS_ROOM) or f.report_verdict in ("full", "at_limit"))]
        rank = {"saturated": 0, "full": 1, "tight": 2}
        out.sort(key=lambda f: (rank.get(f.capacity.status if f.capacity else "", 3), -(f.signals.revenue_eur or 0)))
        return out

    def score(self, site: Site, profile: Profile) -> Score:
        return score(site, profile, self.cluster(site.region, profile), self.shortlist)

    def screen(self, profile: Profile, region: str = "", origin: str = "", q: str = "", min_ha: float | None = None,
               show: str = "") -> list[Score]:
        ql = q.lower().strip()
        out = []
        for s in self.sites:
            if region and s.region != region:
                continue
            if origin and s.origin != origin:
                continue
            if min_ha and (s.area_ha or 0) < min_ha:
                continue
            if ql and ql not in f"{s.name} {s.comune} {s.province}".lower():
                continue
            sc = self.score(s, profile)
            if sc.verdict == "excluded" and show != "all":
                continue
            out.append(sc)
        out.sort(key=lambda x: (VERDICT_ORDER[x.verdict], -x.score, -(x.site.area_ha or 0)))
        return out

    def summary(self, profile: Profile, region: str = "") -> dict:
        scored = [self.score(s, profile) for s in self.sites if not region or s.region == region]
        counts = Counter(x.verdict for x in scored)
        why = Counter(c.label for x in scored if x.verdict == "excluded" for c in x.hard if c.verdict == "fail")
        return {"n": len(scored), "counts": counts, "why": why.most_common(4)}

    def regions(self) -> list[tuple[str, int]]:
        return sorted(Counter(s.region for s in self.sites if s.region).items())

    def fits(self, site: Site) -> list[Score]:
        """The site scored for every plant profile."""
        return [self.score(site, p) for p in self.profiles.values()]
