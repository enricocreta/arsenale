"""Capacity signals from Italian annual filings (bilanci depositati, e.g. AIDA 'Bilanci ottici').

Public procurement data can show that a firm is full, never that it has room. The management report
(relazione sulla gestione) often says it outright: short-time work, 24/7 shifts, hiring trouble, a
new plant, the order backlog. This script reads each PDF, OCRs scanned pages, and pulls those
statements out with the sentence and the page, so every signal can be checked.

    python pipelines/filings/extract_signals.py data/raw/filings/*.pdf

Writes data/terminal/filing_signals.json (one entry per firm, keyed by codice fiscale): a list of
CANDIDATES. Its numbers are not used by the terminal until an analyst confirms them in
data/terminal/report_signals.csv (sentence, page, verdict, value).
The PDFs themselves stay in data/raw/ (licensed documents, never committed).

Rules, in order of strength:
  room       short-time work in use: cassa integrazione / contratto di solidarieta, not negated
  full       running 24/7 or continuous cycle, night or extra shifts, overtime to meet deliveries,
             trouble hiring, a production unit unavailable, backlog >= 2 years of output
  expanding  a new plant, shed or line, or explicitly increased capacity
A firm can be full and expanding at once (RWM, IDV). 'room' wins only if nothing says full.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "terminal" / "filing_signals.json"
TESSDATA = os.environ.get("TESSDATA_PREFIX")

NEG = re.compile(r"\b(non (sarà|è stato|è|sono stati|si è reso) (necessari\w*|fatto ricorso)|senza (il )?ricorso|"
                 r"nessun ricorso|non ha fatto ricorso|non si è fatto ricorso|non (si è )?usufruito|"
                 r"non ha avuto (alcuna )?necessità|non (è|sono) stat\w+ utilizzat|nessuna necessità|"
                 # any "non" up to 8 words before the instrument: "non ha fatto utilizzo dello strumento della
                 # Cassa Integrazione" (Baykar Piaggio 2025) was read as short-time work
                 r"\bnon\b(?:\W+\w+){0,8}?\W+(cassa integrazione|contratt\w* di solidariet))", re.I)
TOC = re.compile(r"\.{5,}|…{2,}")      # table-of-contents lines
PRODUCTION = re.compile(r"stabiliment|line[ae]|reparti?\b|produzion|impiant|officin|sito produttivo", re.I)
ORDERS = re.compile(r"ordin|commess|contratt|acquisizion", re.I)
PATTERNS: dict[str, list[tuple[str, str]]] = {
    "room": [
        ("short_time_work", r"cassa integrazione|contratt\w* di solidariet|ammortizzatori sociali|riduzione dell?e? ore lavorate"),
        ("demand_drop", r"(calo|flessione|contrazione) (degli ordin|della domanda|della produzione)"),
    ],
    "full": [
        ("continuous_operation", r"ciclo continuo|h ?24|24 ore su 24|sette giorni su sette|7 giorni su 7"),
        ("extra_shifts", r"turn[io] (notturn|avvicendat|aggiuntiv|supplementar)|terzo turno|lavoro straordinario|ricorso (al|allo) straordinari"),
        ("hiring_constraint", r"difficolt\w* (di|nel|nell'|a) (assumere|reperire (personale|manodopera|figure|risorse umane|tecnici|operai))|carenza di (personale|manodopera)"),
        ("unit_unavailable", r"indisponibilit\w* (dei|del|di) (repart|impiant|linee)|ritardato avvio"),
        ("long_backlog", r"(orizzonte temporale|traguardano|copertura) (fino al|di) (20[3-4]\d|\d+ anni)|superiore ai \d+ anni"),
    ],
    "expanding": [
        ("new_plant", r"nuov[oa] (stabilimento|capannone|opificio|linea produttiva|linee produttive|reparto|reparti|impianto produttivo)"),
        ("capacity_increase", r"(aument\w*|increment\w*|miglior\w*|ampliament\w*|potenziament\w*) (della|la) (propria )?capacità produttiva"),
    ],
    "control": [
        ("ownership_change", r"cessione del business|cambio di controllo|acquisizione (del|della) (controllo|totalità)|ha (acquisito|ceduto) il 100%"),
    ],
}
# accounting-policy boilerplate mentions plants, shifts and capacity in the abstract
BOILERPLATE = re.compile(r"iscritt\w* (all'attivo|in bilancio)|principi contabili|sono ammortizzat|criteri di valutazione|"
                         r"oneri accessori|vita utile|normale capacità produttiva|OIC \d+|beneficio futuro|"
                         r"capitalizzat|debiti verso fornitori|durata residua", re.I)
MONEY = (r"(?:€|&|euro|eur)?\s*(?:/\s*migl\.?)?\s*(?P<num>\d{1,3}(?:\.\d{3})*(?:,\d+)?|\d+(?:,\d+)?)\s*"
         r"(?P<unit>miliardi|milioni|mln|mio|ME\b|migliaia|migl\.?)?")


@dataclass
class Evidence:
    signal: str
    kind: str
    page: int
    quote: str


@dataclass
class FirmSignals:
    file: str
    name: str = ""
    codice_fiscale: str = ""
    year: str = ""
    pages: int = 0
    ocr_pages: int = 0
    has_management_report: bool = False
    backlog_eur: float | None = None
    output_value_eur: float | None = None    # valore della produzione: activity on long contracts
    revenue_eur: float | None = None
    evidence: list[Evidence] = field(default_factory=list)

    @property
    def status(self) -> str:
        stw = {e.quote for e in self.evidence if e.kind == "short_time_work"}
        full = [e for e in self.evidence if e.signal == "full" and e.quote not in stw]
        years = self.backlog_years
        if full or (years and years >= 2):
            return "full"
        if stw:
            return "room"     # short-time work in use: idle hours exist
        if any(e.signal == "expanding" for e in self.evidence):
            return "expanding"
        return "unclear" if self.has_management_report else "no_report"

    @property
    def backlog_years(self) -> float | None:
        base = self.output_value_eur or self.revenue_eur
        return round(self.backlog_eur / base, 1) if self.backlog_eur and base else None


def page_texts(pdf: Path) -> tuple[list[str], int]:
    cache = pdf.with_suffix(".pages.json")
    if cache.exists() and cache.stat().st_mtime > pdf.stat().st_mtime:
        c = json.loads(cache.read_text())
        return c["pages"], c["ocr"]
    pages, ocr = _page_texts(pdf)
    cache.write_text(json.dumps({"pages": pages, "ocr": ocr}, ensure_ascii=False))
    return pages, ocr


def _page_texts(pdf: Path) -> tuple[list[str], int]:
    n = int(re.search(r"Pages:\s+(\d+)", subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True).stdout)[1])
    raw = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout.split("\f")
    pages, ocr = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(n):
            t = raw[i] if i < len(raw) else ""
            if len(t.strip()) < 200 and TESSDATA:          # scanned page: OCR it
                img = Path(tmp) / f"p{i}"
                subprocess.run(["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-r", "200", "-gray", "-png",
                                "-singlefile", str(pdf), str(img)], check=True)
                t = subprocess.run(["tesseract", f"{img}.png", "-", "-l", "ita", "--psm", "6"],
                                   capture_output=True, text=True).stdout
                ocr += 1
            pages.append(t)
    return pages, ocr


def sentences(text: str) -> list[str]:
    flat = re.sub(r"[ \t]+", " ", re.sub(r"-\n\s*", "", text))
    flat = re.sub(r"\s*\n\s*", " ", flat)
    return [s.strip() for s in re.split(r"(?<=[.;:])\s+(?=[A-ZÈ“\"(•\-])", flat) if len(s.strip()) > 25]


def to_eur(num: str, unit: str | None) -> float | None:
    try:
        v = float(num.replace(".", "").replace(",", "."))
    except ValueError:
        return None
    u = (unit or "").lower()
    if u.startswith("mili") and "ardi" in u:
        return v * 1e9
    if u.startswith(("milion", "mln", "mio", "me")):
        return v * 1e6
    if u.startswith("migl"):
        return v * 1e3
    return v


def amount_after(sentence: str, label: str) -> float | None:
    m = re.search(label + r"[^\d€&]{0,80}?" + MONEY, sentence, re.I)
    if not m:
        return None
    unit = m.group("unit")
    if not unit and re.search(r"[€&]\s*/\s*migl|migl\.", sentence[:m.start("num")], re.I):
        unit = "migl"
    if not unit:
        return None     # a bare number after "portafoglio ordini" is a page number or a count, not euros
    return to_eur(m.group("num"), unit)


def extract(pdf: Path) -> FirmSignals:
    pages, ocr = page_texts(pdf)
    fs = FirmSignals(file=pdf.name, pages=len(pages), ocr_pages=ocr)
    head = "\n".join(pages[:3])
    if m := re.search(r"Denominazione:?\s+(.+)", head):
        fs.name = m[1].strip()
    if m := re.search(r"Codice Fiscale\s+(\d{11})", head):
        fs.codice_fiscale = m[1]
    if m := re.search(r"Bilancio di esercizio al (\d{2}/\d{2}/(\d{4}))", head):
        fs.year = m[2]
    seen: set[tuple[str, int]] = set()
    for pno, text in enumerate(pages, 1):
        if re.search(r"relazione (sulla|della) gestione", text, re.I):
            fs.has_management_report = True
        for s in sentences(text):
            if fs.backlog_eur is None and re.search(r"portafoglio ordini|carico di lavoro|backlog", s, re.I):
                v = amount_after(s, r"(?:portafoglio ordini|carico di lavoro|backlog)")
                if v and v > 1e6:
                    fs.backlog_eur = v
                    fs.evidence.append(Evidence("info", "backlog", pno, s[:400]))
            if fs.output_value_eur is None and re.search(r"valore della produzione", s, re.I):
                v = amount_after(s, r"valore della produzione(?: \(ricavi\))?")
                if v and v > 1e6:
                    fs.output_value_eur = v
            if fs.revenue_eur is None and re.search(r"(fatturato|ricavi)", s, re.I):
                v = amount_after(s, r"(?:fatturato|ricavi)(?: delle vendite)?(?: e delle prestazioni)?")
                if v and v > 1e6 and re.search(r"milioni|mln|migl|euro|€", s, re.I):
                    fs.revenue_eur = v
            for signal, rules in PATTERNS.items():
                for kind, pat in rules:
                    if (kind, pno) in seen or not re.search(pat, s, re.I):
                        continue
                    if signal == "room" and NEG.search(s):
                        continue        # "non sarà necessario il ricorso alla Cassa Integrazione" is the opposite
                    if len(s) > 700 or BOILERPLATE.search(s) or TOC.search(s):
                        continue        # tables, OCR run-ons, accounting policy, tables of contents
                    if kind == "continuous_operation" and not PRODUCTION.search(s):
                        continue        # "the aircraft fly seven days a week" is the customer, not the plant
                    if kind == "long_backlog" and not ORDERS.search(s):
                        continue
                    seen.add((kind, pno))
                    fs.evidence.append(Evidence(signal, kind, pno, s[:400]))
    return fs


def main(paths: list[str]) -> int:
    data = json.loads(OUT.read_text()) if OUT.exists() else {}
    for p in paths:
        fs = extract(Path(p))
        key = fs.codice_fiscale or fs.file
        data[key] = asdict(fs) | {"status": fs.status, "backlog_years": fs.backlog_years}
        kinds = sorted({e.kind for e in fs.evidence if e.signal != "info"})
        print(f"{fs.name[:40]:40} {fs.year} {fs.status:10} backlog {fs.backlog_eur or 0:>14,.0f} "
              f"({fs.backlog_years or '-'} y)  ocr {fs.ocr_pages:3}/{fs.pages:<3} {', '.join(kinds)}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
