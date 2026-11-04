import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipelines" / "filings"))
import extract_signals as x  # noqa: E402


def hits(sentence):
    out = []
    for signal, rules in x.PATTERNS.items():
        for kind, pat in rules:
            if not re.search(pat, sentence, re.I):
                continue
            if signal == "room" and x.NEG.search(sentence):
                continue
            if x.BOILERPLATE.search(sentence) or x.TOC.search(sentence):
                continue
            if kind == "continuous_operation" and not x.PRODUCTION.search(sentence):
                continue
            if kind == "long_backlog" and not x.ORDERS.search(sentence):
                continue
            out.append(kind)
    return out


@pytest.mark.parametrize("text,expected", [
    ("Nel corso dell'esercizio la Società non ha fatto utilizzo dello strumento della Cassa Integrazione.", []),
    ("Nel primo semestre si è fatto ricorso al Contratto di Solidarietà.", ["short_time_work"]),
    ("Non sarà necessario il ricorso alla Cassa Integrazione Ordinaria.", []),
    ("Durante il 2025, la Società non ha avuto alcuna necessità di ricorrere agli ammortizzatori sociali.", []),
    ("Nel periodo 2025 non si è usufruito della Cassa Integrazione.", []),
    ("Le linee di Domusnovas hanno lavorato a ciclo continuo h24 per sette giorni su sette.", ["continuous_operation"]),
    ("Questi velivoli volano in media 11 ore al giorno, sette giorni su sette.", []),
    ("La difficoltà di assumere nuovi dipendenti a Bolzano ha portato a diversificare le assunzioni.", ["hiring_constraint"]),
    ("Il rischio di liquidità può insorgere dalle difficoltà di reperire le risorse finanziarie.", []),
    ("Non vi sono passività verso fornitori di durata residua superiore ai 5 anni.", []),
    ("Ricorso agli ammortizzatori sociali ........................... 77", []),
    ("È in completamento un nuovo capannone destinato ad aumentare la capacità produttiva.", ["new_plant", "capacity_increase"]),
])
def test_signal_rules(text, expected):
    assert hits(text) == expected


@pytest.mark.parametrize("sentence,label,eur", [
    ("Il portafoglio ordini di fine esercizio è pari a 757 milioni di Euro, di cui:", r"portafoglio ordini", 757e6),
    ("Il Carico di lavoro (Backlog), da sviluppare nei prossimi anni, ammonta a &/migl. 3.085.634, in incremento",
     r"carico di lavoro", 3_085_634e3),
    ("il portafoglio ordini, i ricavi, la strategia commerciale 60", r"portafoglio ordini", None),
])
def test_amounts(sentence, label, eur):
    assert x.amount_after(sentence, label) == eur
