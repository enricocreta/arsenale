from datetime import date

import pytest

from arsenale.rules import load_rules
from arsenale.terminal.data import Terminal
from arsenale.terminal.tenders import Tender, fit, track_record, weights

from test_terminal import write

AS_OF = date(2026, 11, 24)


def tender(**kw) -> Tender:
    base = dict(ref="1-2026", published="2026-11-01", deadline=date(2026, 12, 10), deadline_kind="tenders",
                title="Munizioni", subject="Ammunition", buyer="Agencja Uzbrojenia", buyer_country="PL",
                cpv=("35330000",), legal_basis="32009L0081", procedure="restricted", value=None, currency="")
    return Tender(**(base | kw))


def test_classes_follow_the_cpv_hierarchy():
    x = tender(cpv=("35300000", "35330000", "50000000", "24615000"))
    assert x.classes == ("353", "3533", "500", "24615")
    w = {"353": 1.0, "3533": 1.0, "500": 1.0, "24615": 1.0}
    assert fit(x, ("35330",), w)[1] == ("353", "3533")          # a specific sale fits the generic code
    assert fit(tender(cpv=("35331100",)), ("35300",), {"35331": 1.0})[0] == 1.0   # and the other way round
    assert fit(x, ("34100",), w)[0] == 0


def test_rare_classes_weigh_more():
    idf = {"35330": 3.0, "50000": 0.2, "50100": 0.5}
    w = weights(tender(cpv=("35330000", "50000000")), idf)
    assert w == {"3533": 3.0, "500": 0.2}          # '50000' cut to '500'; 50100 sits under '501', not here
    share, _ = fit(tender(cpv=("35330000", "50000000")), ("35330",), w)
    assert share > 0.8                                           # ammunition maker fits an ammo + repairs call
    share, _ = fit(tender(cpv=("35330000", "50000000")), ("50000",), w)
    assert share < 0.2                                           # a repair shop does not


def test_noise_flags():
    assert tender(cpv=tuple(f"{c}000" for c in range(30100, 30100 + 13 * 100, 100))).broad
    assert tender(deadline=date(2034, 1, 1)).standing(AS_OF)
    assert not tender().standing(AS_OF) and tender().days_left(AS_OF) == 16
    assert tender().url.endswith("/1-2026") and tender().defence_directive


@pytest.fixture
def tt(tmp_path):
    base = {"vat": "", "role": "unverified", "categories": "", "size": "", "sources": "TED", "evidence": "",
            "lei": "", "parent_name": "", "parent_country": "", "owner_nationality": "", "awards": "3",
            "last_award": "2026-01-01", "tax_code": ""}
    write(tmp_path / "registry" / "suppliers_PUBLIC.csv", [
        base | {"id": "A1", "name": "Munizioni Srl", "country": "IT", "segments": "weapons_ammunition", "cpv5": "35330"},
        base | {"id": "A2", "name": "Ammo Sp. z o.o.", "country": "PL", "segments": "weapons_ammunition",
                "cpv5": "35330;35300", "awards": "9"},
        base | {"id": "A3", "name": "Ammo Inc", "country": "US", "segments": "weapons_ammunition", "cpv5": "35330"},
        base | {"id": "A4", "name": "Rivendita Srl", "country": "IT", "segments": "", "cpv5": "35330",
                "role": "distributor"},
        base | {"id": "A5", "name": "Officina Srl", "country": "IT", "segments": "machinery", "cpv5": "50000;42600"},
    ])
    write(tmp_path / "registry" / "awards.csv", [
        {"firm_id": "A2", "source": "TED", "date": "2025-03-01", "ref": "x", "value_eur": "", "cpv": "35331100",
         "buyer": "", "buyer_country": "PL"},
        {"firm_id": "A2", "source": "TED", "date": "2025-04-01", "ref": "y", "value_eur": "", "cpv": "35300000",
         "buyer": "", "buyer_country": "PL"},
        {"firm_id": "A1", "source": "TED", "date": "2025-04-01", "ref": "z", "value_eur": "", "cpv": "50000000",
         "buyer": "", "buyer_country": "IT"}])
    row = {"ref": "1-2026", "published": "2026-11-01", "deadline": "2026-12-10", "deadline_kind": "tenders",
           "title": "Dostawa amunicji", "subject": "Ammunition", "buyer": "Agencja Uzbrojenia", "buyer_country": "PL",
           "cpv": "35330000", "legal_basis": "32009L0081", "procedure": "restricted", "value": "", "currency": ""}
    write(tmp_path / "terminal" / "tenders.csv", [
        row,
        row | {"ref": "2-2026", "deadline": "2026-11-01"},                                   # closed: dropped
        row | {"ref": "3-2026", "deadline": "2034-01-01", "subject": "Qualification system"},  # standing
        row | {"ref": "4-2026", "cpv": "42600000", "subject": "Machine tools", "value": "250000", "currency": "EUR"},
    ])
    return Terminal(tmp_path, as_of=AS_OF)


def test_bidders_and_tenders_for(tt):
    el = load_rules().eligible
    assert [x.ref for x in tt.tenders] == ["1-2026", "4-2026", "3-2026"]
    b = tt.bidders(tt.tender("1-2026"), el)
    assert [f.id for f, *_ in b] == ["A2", "A1"]       # no US firm, no reseller; longer ammo record first
    assert b[0][3] == 2 and b[1][3] == 0
    assert [x.ref for x, *_ in tt.tenders_for(tt.by_id["A1"], el)] == ["1-2026"]   # standing call left out
    assert [x.ref for x, *_ in tt.tenders_for(tt.by_id["A5"], el)] == ["4-2026"]
    assert tt.tenders_for(tt.by_id["A3"], el) == []


def test_track_record_counts_matching_awards(tt):
    assert track_record(tt.awards_of("A2"), ("3533",)) == 2      # 35331100 and the generic 35300000


def test_tender_pages(tt, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from arsenale.registry import SAMPLE_SUPPLIERS, load_registry
    from arsenale.web.app import create_app
    monkeypatch.delenv("ARSENALE_PASSWORD", raising=False)
    c = TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'w.db'}", registry=load_registry(SAMPLE_SUPPLIERS),
                              terminal=tt))
    r = c.get("/terminal/tenders")
    assert r.status_code == 200 and "Ammunition" in r.text and "Qualification system" not in r.text
    assert "Qualification system" in c.get("/terminal/tenders?show=all").text
    assert "Machine tools" not in c.get("/terminal/tenders?bidder=PL").text   # no Polish firm fits it
    assert "€250k" in c.get("/terminal/tenders?q=machine").text
    d = c.get("/terminal/tenders/1-2026")
    assert d.status_code == 200 and "Ammo Sp. z o.o." in d.text and "Ammo Inc" not in d.text
    assert "Munizioni Srl" not in c.get("/terminal/tenders/1-2026?bidder=PL").text
    assert c.get("/terminal/tenders/2-2026").status_code == 404                 # closed
    assert "Open tenders it could bid for" in c.get("/terminal/firms/A1").text


def test_no_tenders_file(tmp_path):
    write(tmp_path / "registry" / "suppliers_PUBLIC.csv", [{"id": "X", "name": "X", "country": "IT"}])
    t = Terminal(tmp_path, as_of=AS_OF)
    assert t.tenders == [] and t.tenders_for(t.by_id["X"], load_rules().eligible) == []
