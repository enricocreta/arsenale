"""Origin rules: which countries count toward the SAFE threshold, which block, which need review."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_RULES = Path(__file__).resolve().parents[2] / "rules" / "safe.toml"

# Origin classes, in the order a report sorts them
ELIGIBLE = "eligible"          # counts toward the threshold
AGREEMENT = "agreement"        # eligible only if the audit switches the agreement on
NON_ELIGIBLE = "non_eligible"  # third country, allowed but counts against
REVIEW = "review"              # third country that needs counsel's view
RESTRICTED = "restricted"      # blocks the product
UNKNOWN = "unknown"            # origin not established yet


@dataclass(frozen=True)
class Rules:
    name: str
    version: str
    threshold: float
    eligible: frozenset[str]
    agreement: dict[str, str] = field(default_factory=dict)
    restricted: dict[str, str] = field(default_factory=dict)
    review: dict[str, str] = field(default_factory=dict)

    def classify(self, country: str | None, agreements_on: frozenset[str] = frozenset()) -> str:
        if not country:
            return UNKNOWN
        c = country.upper()
        if c in self.restricted:
            return RESTRICTED
        if c in self.eligible:
            return ELIGIBLE
        if c in self.agreement:
            return ELIGIBLE if c in agreements_on else AGREEMENT
        if c in self.review:
            return REVIEW
        return NON_ELIGIBLE

    def note(self, country: str | None) -> str:
        if not country:
            return ""
        c = country.upper()
        return self.restricted.get(c) or self.agreement.get(c) or self.review.get(c) or ""

    @staticmethod
    def counts(origin_class: str) -> bool:
        """Does a line of this class count toward the eligible share?"""
        return origin_class == ELIGIBLE


def load_rules(path: str | Path | None = None) -> Rules:
    data = tomllib.loads(Path(path or DEFAULT_RULES).read_text(encoding="utf-8"))
    return Rules(
        name=data["name"],
        version=str(data.get("version", "")),
        threshold=float(data["threshold"]),
        eligible=frozenset(c.upper() for c in data["eligible"]),
        agreement={k.upper(): v for k, v in data.get("agreement", {}).items()},
        restricted={k.upper(): v for k, v in data.get("restricted", {}).items()},
        review={k.upper(): v for k, v in data.get("review", {}).items()},
    )


# ISO 3166-1 alpha-2 for the names people actually type in a bill of materials
COUNTRY_ALIASES = {
    "italy": "IT", "italia": "IT", "germany": "DE", "germania": "DE", "deutschland": "DE",
    "france": "FR", "francia": "FR", "spain": "ES", "spagna": "ES", "españa": "ES",
    "poland": "PL", "polonia": "PL", "netherlands": "NL", "olanda": "NL", "paesi bassi": "NL",
    "holland": "NL", "belgium": "BE", "belgio": "BE", "austria": "AT", "sweden": "SE", "svezia": "SE",
    "finland": "FI", "finlandia": "FI", "denmark": "DK", "danimarca": "DK", "ireland": "IE",
    "irlanda": "IE", "portugal": "PT", "portogallo": "PT", "greece": "GR", "grecia": "GR",
    "czech republic": "CZ", "czechia": "CZ", "repubblica ceca": "CZ", "slovakia": "SK",
    "slovacchia": "SK", "slovenia": "SI", "croatia": "HR", "croazia": "HR", "hungary": "HU",
    "ungheria": "HU", "romania": "RO", "bulgaria": "BG", "estonia": "EE", "latvia": "LV",
    "lettonia": "LV", "lithuania": "LT", "lituania": "LT", "luxembourg": "LU", "lussemburgo": "LU",
    "malta": "MT", "cyprus": "CY", "cipro": "CY", "norway": "NO", "norvegia": "NO",
    "iceland": "IS", "islanda": "IS", "liechtenstein": "LI", "ukraine": "UA", "ucraina": "UA",
    "switzerland": "CH", "svizzera": "CH", "united kingdom": "GB", "uk": "GB", "el": "GR", "regno unito": "GB",
    "great britain": "GB", "england": "GB", "united states": "US", "usa": "US", "stati uniti": "US",
    "u.s.": "US", "us": "US", "canada": "CA", "china": "CN", "cina": "CN", "prc": "CN",
    "taiwan": "TW", "japan": "JP", "giappone": "JP", "south korea": "KR", "korea": "KR",
    "corea del sud": "KR", "israel": "IL", "israele": "IL", "turkey": "TR", "turchia": "TR",
    "türkiye": "TR", "india": "IN", "vietnam": "VN", "viet nam": "VN", "malaysia": "MY",
    "singapore": "SG", "thailand": "TH", "mexico": "MX", "messico": "MX", "russia": "RU",
    "russian federation": "RU", "belarus": "BY", "bielorussia": "BY", "iran": "IR",
    "north korea": "KP", "corea del nord": "KP", "australia": "AU", "brazil": "BR", "brasile": "BR",
    "tunisia": "TN", "morocco": "MA", "marocco": "MA",
}


def normalize_country(value: object) -> str | None:
    """'Germany', 'germania', 'DE', ' de ' -> 'DE'. Returns None when it cannot tell."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "none", "n/a", "na", "-", "?", "unknown", "sconosciuto"}:
        return None
    alias = COUNTRY_ALIASES.get(s.lower())
    if alias:
        return alias
    if len(s) == 2 and s.isalpha():
        return s.upper()
    return None
