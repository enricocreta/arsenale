import csv
from datetime import date

import pytest

from arsenale.terminal.data import Terminal
from arsenale.terminal.model import Backlog, Exposure, InputCategory, Signals, capacity, simulate

AS_OF = date(2026, 10, 15)


# ---------------------------------------------------------------- capacity
def test_capacity_matches_hand_calculation():
    # the worked example the old terminal showed for Iveco's placeholder inputs
    sig = Signals(revenue_eur=1e9, headcount=1500, capex_eur=40e6, open_production_roles=80,
                  reported_backlog_eur=3e9, announced_capacity_eur=100e6, announced_capacity_date=date(2027, 3, 1))
    bl = Backlog(backlog_eur=11e6, committed_12m_eur=11e6, high_conf_pct=0.2)
    c = capacity(sig, bl, AS_OF)
    assert c.committed_12m_eur == pytest.approx(1.2e9)          # 3bn x 1/2.5 (schedule unreliable)
    assert c.capacity_now_eur == pytest.approx(1.25e9)
    assert c.saturation == pytest.approx(0.96)
    assert c.capex_add_eur == pytest.approx(15e6)               # (40 - 30) x 1.5
    assert c.hire_add_eur == pytest.approx(80 / 1500 * 1.25e9 * 0.5)
    assert c.plant_add_eur == 100e6
    assert c.saturation_12m == pytest.approx(1.2e9 / (1.25e9 + 15e6 + c.hire_add_eur + 100e6))
    assert c.confidence == "high" and c.status == "tight"        # 96% now, ~87% in 12 months


def test_plant_outside_window_and_no_revenue():
    sig = Signals(revenue_eur=1e8, announced_capacity_eur=50e6, announced_capacity_date=date(2028, 1, 1))
    assert capacity(sig, None, AS_OF).plant_add_eur == 0
    c = capacity(Signals(), Backlog(5e6, 2e6), AS_OF)
    assert c.saturation is None and c.confidence == "no_revenue" and c.committed_12m_eur == 2e6


def test_low_public_floor_says_nothing():
    c = capacity(Signals(revenue_eur=100e6), Backlog(20e6, 10e6), AS_OF)
    assert c.is_floor and c.saturation == pytest.approx(0.08) and c.status == "unknown"
    c = capacity(Signals(revenue_eur=100e6), Backlog(200e6, 130e6), AS_OF)
    assert c.status == "saturated"                               # even the floor exceeds capacity (125m)


# ---------------------------------------------------------------- stress
CAT = InputCategory("li_ion_cells", "Li-ion cells", replace_months=6, replace_ceiling=0.6, stock_months=2,
                    direct={"CN": 0.67, "HU": 0.17}, lookthrough={"CN": 0.70, "HU": 0.14})


def test_stress_path_by_hand():
    r = simulate([Exposure("li_ion_cells")], {"li_ion_cells": CAT}, {"CN"}, duration=6)
    # 70% blocked; alternatives ramp to 60% of it over 6 months; 2 months of stock.
    # stock drawn: m1 0.70, m2 0.63, m3 0.56 (leaves 0.11), m4 needs 0.49 and gets 0.11
    expected = [1.0, 1.0, 1.0, 0.51 + 0.11, 1 - 0.7 * 0.6, 1 - 0.7 * 0.5] + [1.0] * 6
    assert r.output == pytest.approx(expected)
    assert r.worst_month == 5 and r.worst_output == pytest.approx(0.58) and r.months_impaired == 3
    assert r.binding_input == "Li-ion cells"


def test_stress_unaffected_and_own_mix():
    r = simulate([Exposure("li_ion_cells")], {"li_ion_cells": CAT}, {"US"}, duration=6)
    assert r.worst_output == 1.0 and r.months_impaired == 0 and r.binding_input == ""
    own = simulate([Exposure("li_ion_cells", origin_override={"KR": 1.0}, source="client")],
                   {"li_ion_cells": CAT}, {"CN"}, duration=6)
    assert own.worst_output == 1.0


def test_undeliverable_demand_counts_only_the_shock():
    c = capacity(Signals(revenue_eur=120e6), Backlog(300e6, 100e6), AS_OF)   # 100m committed vs 150m capacity
    r = simulate([Exposure("li_ion_cells", stock_months=0)], {"li_ion_cells": CAT}, {"CN"}, duration=6, cap=c)
    assert r.unmet_due_to_shock_eur > 0
    calm = simulate([Exposure("li_ion_cells")], {"li_ion_cells": CAT}, {"US"}, duration=6, cap=c)
    assert calm.unmet_due_to_shock_eur == 0


# ---------------------------------------------------------------- data join
def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


@pytest.fixture
def mini(tmp_path):
    base = {"vat": "", "role": "unverified", "categories": "", "size": "", "sources": "ANAC", "evidence": "",
            "lei": "", "parent_name": "", "parent_country": "", "owner_nationality": "", "awards": "3",
            "last_award": "2026-01-01"}
    write(tmp_path / "registry" / "suppliers_PUBLIC.csv", [
        base | {"id": "P1", "name": "Mecc Srl", "country": "IT", "tax_code": "01234567890",
                "segments": "military_vehicles;machinery"},
        base | {"id": "P2", "name": "Lenti GmbH", "country": "DE", "tax_code": "", "segments": "instruments_optics",
                "parent_name": "Optics Inc", "parent_country": "US"},
        base | {"id": "P3", "name": "Rivendita Forniture Srl", "country": "IT", "tax_code": "", "segments": "",
                "role": "distributor"},
    ])
    write(tmp_path / "terminal" / "input_categories.csv", [
        {"category": "li_ion_cells", "label": "Li-ion", "cn_codes": "850760", "replace_months": "6",
         "replace_ceiling": "0.6", "stock_months": "2"},
        {"category": "electric_motors", "label": "Motors", "cn_codes": "8501", "replace_months": "4",
         "replace_ceiling": "0.9", "stock_months": "2"}])
    write(tmp_path / "terminal" / "trade_exposure.csv", [
        {"category": "li_ion_cells", "origin": "CN", "direct_value_eur": "1", "direct_share": "0.67",
         "lookthrough_share": "0.7", "origin_label": "China", "year": "2025"}])
    write(tmp_path / "terminal" / "backlog_IT.csv", [
        {"codice_fiscale": "01234567890", "backlog_eur": "90000000", "committed_12m_eur": "60000000",
         "backlog_high_conf_pct": "0.8", "defense_backlog_pct": "1", "active_contracts": "4"}])
    write(tmp_path / "terminal" / "signals.csv", [
        {"name": "Mecc Srl", "codice_fiscale": "1234567890", "revenue_eur": "50000000", "revenue_year": "2025",
         "headcount": "200", "capex_eur": "", "open_production_roles": "", "reported_backlog_eur": "",
         "announced_capacity_eur": "", "announced_capacity_date": ""}])
    return Terminal(tmp_path, as_of=AS_OF)


def test_join_and_inference(mini):
    f = mini.by_id["P1"]
    assert f.signals.revenue_eur == 50e6                         # tax code matched despite the lost leading zero
    assert f.capacity.saturation == pytest.approx(60e6 / 62.5e6) and f.capacity.status == "tight"
    assert {e.category for e in f.exposures} == {"li_ion_cells", "electric_motors"}
    assert f.exposure_source == "inferred"
    assert mini.by_id["P2"].control_country == "US"


def test_search_filters(mini):
    from arsenale.rules import load_rules
    rules = load_rules()
    assert [f.id for f in mini.search()] == ["P1", "P2"]         # distributor hidden; firm with data first
    assert [f.id for f in mini.search(control="eligible", rules=rules)] == ["P1"]
    assert [f.id for f in mini.search(status="tight")] == ["P1"]
    assert [f.id for f in mini.search(q="lenti")] == ["P2"]


def test_supplier_list_parse_and_match(mini):
    import io
    from openpyxl import Workbook
    from arsenale.registry import Registry, Supplier
    from arsenale.terminal.lists import match_list, parse_list
    wb = Workbook()
    ws = wb.active
    ws.append(["Elenco fornitori"])
    ws.append(["Fornitore", "Partita IVA", "Paese", "Spesa annua"])
    ws.append(["MECC S.R.L.", "", "Italia", "1.200.000"])
    ws.append(["Sconosciuta Spa", "", "IT", 5000])
    buf = io.BytesIO()
    wb.save(buf)
    reg = Registry([Supplier(id=f.id, name=f.name, vat=None, country=f.country, role=f.role, categories=(),
                             certifications=(), capacity="unknown", lead_time_weeks=None) for f in mini.firms], [])
    rows = match_list(parse_list(buf.getvalue(), "x.xlsx"), reg)
    assert rows[0]["firm_id"] == "P1" and rows[0]["spend"] == 1.2e6 and rows[0]["country"] == "IT"
    assert rows[1]["firm_id"] == "" and rows[1]["row"] == 4


# ---------------------------------------------------------------- web
def test_terminal_pages(mini, tmp_path, monkeypatch):
    import io
    from fastapi.testclient import TestClient
    from openpyxl import Workbook
    from arsenale.registry import SAMPLE_SUPPLIERS, load_registry
    from arsenale.web.app import create_app
    monkeypatch.delenv("ARSENALE_PASSWORD", raising=False)
    c = TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'w.db'}", registry=load_registry(SAMPLE_SUPPLIERS),
                              terminal=mini))
    r = c.get("/terminal")
    assert r.status_code == 200 and "Mecc Srl" in r.text and "Rivendita" not in r.text   # resellers hidden
    assert "Controlled from US" in c.get("/terminal?q=lenti").text
    f = c.get("/terminal/firms/P1?block=CN&duration=6")
    assert f.status_code == 200 and "96%" in f.text and "Output falls to" in f.text      # 60m / 62.5m
    assert c.get("/terminal/firms/P1?utilization=60").text.count("72%") >= 1             # 60m / (50m/0.6)
    assert c.get("/terminal/firms/nope").status_code == 404
    s = c.get("/terminal/stress?block=CN&duration=3")
    assert s.status_code == 200 and "who stops delivering" in s.text
    csv_ = c.get("/terminal/export.csv").text.splitlines()
    assert csv_[0].startswith("id,name") and len(csv_) == 3
    wb = Workbook()
    wb.active.append(["Supplier", "Country", "Spend"])
    wb.active.append(["Mecc Srl", "IT", 1000])
    wb.active.append(["Nobody GmbH", "DE", 50])
    buf = io.BytesIO()
    wb.save(buf)
    up = c.post("/terminal/lists", files={"file": ("s.xlsx", buf.getvalue())}, data={"name": "Base"},
                follow_redirects=False)
    assert up.status_code == 303
    page = c.get(up.headers["location"]).text
    assert "1 / 2" in page and "Nobody GmbH" in page
    bad = c.post("/terminal/lists", files={"file": ("s.xlsx", b"nonsense")})
    assert bad.status_code == 422


def test_implausible_public_floor_is_a_data_check():
    c = capacity(Signals(revenue_eur=1e6), Backlog(400e6, 300e6), AS_OF)   # framework ceiling vs 1m revenue
    assert c.saturation > 100 and c.status == "check"


def test_report_signals_join_and_filter(mini, tmp_path):
    write(tmp_path / "terminal" / "report_signals.csv", [
        {"firm": "1234567890", "year": "2025", "verdict": "room", "signal": "short_time_work",
         "finding": "Short-time work in H1", "quote": "contratto di solidarietà", "page": "43", "document": "Bilancio"}])
    t = Terminal(tmp_path, as_of=AS_OF)
    f = t.by_id["P1"]
    assert f.report_verdict == "room" and f.report[0]["page"] == "43"   # tax code matched without leading zero
    assert [x.id for x in t.search(report="room")] == ["P1"]
    assert t.by_id["P2"].report_verdict == "none"


def test_small_public_book_does_not_set_burn_rate_of_large_backlog():
    # RWM 2025: EUR 757m reported backlog, EUR 0.2m of public contracts mostly due within 12 months
    c = capacity(Signals(revenue_eur=311e6, reported_backlog_eur=757e6), Backlog(217e3, 196e3, 0.58), AS_OF)
    assert c.burn_source == "horizon" and c.committed_12m_eur == pytest.approx(757e6 / 2.5)



# ---------------------------------------------------------------- investor view
def test_ownership_kinds():
    from types import SimpleNamespace as N
    from arsenale.terminal.invest import ownership
    base = dict(name="Mecc Srl", country="IT", parent_name="", parent_country="", parent_exception="")
    k = lambda **kw: ownership(N(**(base | kw)))[0]  # noqa: E731
    assert k(fin={"guo_name": "MR MARIO ROSSI", "guo_country": "IT"}) == "family"
    assert k(fin={"guo_name": "BAIN CAPITAL EUROPE FUND VI, SCSP", "guo_country": "LU"}) == "fund"
    assert k(fin={"guo_name": "REPUBBLICA ITALIANA", "guo_country": "IT"}) == "state"
    assert k(fin={"guo_name": "MECC SRL", "guo_country": "IT"}) == "no_control"
    assert k(fin={"guo_name": "ROSSI HOLDING S.R.L.", "guo_country": "IT"}) == "holding"
    assert k(fin={"guo_name": "ABB LTD", "guo_country": "CH"}) == "foreign"
    assert k(fin={"guo_name": "X SPA", "guo_country": "IT", "guo_type": "Individuo o famiglia"}) == "family"
    assert k(fin={}, parent_exception="NATURAL_PERSONS") == "family"
    assert k(fin={}) == "unknown"


def test_customer_groups_and_momentum():
    from arsenale.terminal.data import Award
    from arsenale.terminal.invest import customers, momentum
    aw = [Award("2026-05-01", "ANAC", "1", 8e6, "", "COMANDO BRIGATA ALPINA TAURINENSE", "IT"),
          Award("2026-03-01", "ANAC", "2", 1e6, "", "COMANDO PROVINCIALE VIGILI DEL FUOCO", "IT"),
          Award("2025-02-01", "TED", "3", 1e6, "", "Bundesamt für Ausrüstung", "DE"),
          Award("2025-01-01", "ANAC", "4", None, "", "NSPA", "LU")]
    c = customers(aw)
    assert c["groups"][0] == ("Italian Ministry of Defence", 0.8) and c["metric"] == "value"
    assert dict(c["groups"])["Italian police and interior"] == 0.1 and "DE" in c["countries"]
    m = momentum(aw, AS_OF)                      # 12m to 2026-10-15: two awards, 9m; year before: two, 1m
    assert m["n_12m"] == 2 and m["n_prev"] == 2 and m["ratio"] == 9


def test_capital_need_scores_and_screen(mini, tmp_path, monkeypatch):
    from arsenale.rules import load_rules
    f = mini.by_id["P1"]                         # tight (96%), public book 90m on 50m revenue = 1.8 years
    p = mini.investor(f, load_rules().eligible)
    assert p["need"].score == 2 and p["need"].level == "medium"
    assert [why for _, why in p["need"].reasons] == ["Running close to capacity",
                                                     "Order book at least 1.8 years of revenue"]
    assert p["owner_kind"] == "unknown" and not p["fit"]
    from fastapi.testclient import TestClient
    from arsenale.registry import SAMPLE_SUPPLIERS, load_registry
    from arsenale.web.app import create_app
    monkeypatch.delenv("ARSENALE_PASSWORD", raising=False)
    c = TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'w.db'}", registry=load_registry(SAMPLE_SUPPLIERS),
                              terminal=mini))
    r = c.get("/terminal/invest")
    assert r.status_code == 200 and "Mecc Srl" in r.text and "Lenti" not in r.text   # Italy, with accounts
    assert "Medium" in r.text and "1.8 yrs" in r.text
    assert c.get("/terminal/invest.csv").text.splitlines()[1].startswith("P1,Mecc Srl,IT")
    s = c.get("/terminal/invest/sheets")
    assert s.status_code == 200 and s.text.count('class="sheet"') == 1 and "Why it may need capital" in s.text
    assert c.get("/terminal/firms/P1/sheet").status_code == 200
    assert "For an investor" in c.get("/terminal/firms/P1").text


def test_aida_universe_firms_join(mini, tmp_path):
    write(tmp_path / "terminal" / "aida_universe.csv", [
        {"name": "Subfornitore Srl", "codice_fiscale": "9876543210", "vat": "", "province": "Varese",
         "ateco": "254000", "description": "Componenti per munizioni"},
        {"name": "Mecc Srl", "codice_fiscale": "01234567890", "vat": "", "province": "", "ateco": "", "description": ""}])
    t = Terminal(tmp_path, as_of=AS_OF)
    new = [f for f in t.firms if f.aida_only]
    assert [f.id for f in new] == ["A09876543210"]                  # the registry firm is not duplicated
    assert new[0].segments == ("weapons_ammunition",) and new[0].role == "manufacturer"


def test_duplicate_registry_entries_merge(tmp_path):
    base = {"vat": "", "role": "unverified", "categories": "", "size": "", "evidence": "", "lei": "",
            "parent_name": "", "parent_country": "", "owner_nationality": "", "last_award": "2026-01-01",
            "tax_code": "", "segments": "aerospace"}
    write(tmp_path / "registry" / "suppliers_PUBLIC.csv", [
        base | {"id": "P1", "name": "Planetek Italia S.r.l.", "country": "IT", "vat": "IT04555490723",
                "tax_code": "04555490723", "awards": "5", "sources": "ANAC"},
        base | {"id": "P2", "name": "PLANETEK ITALIA SRL", "country": "IT", "awards": "1", "sources": "TED"},
        base | {"id": "P3", "name": "Rossi Srl", "country": "IT", "vat": "IT01111111111", "awards": "2", "sources": "ANAC"},
        base | {"id": "P4", "name": "ROSSI S.R.L.", "country": "IT", "vat": "IT02222222222", "awards": "3", "sources": "ANAC"},
    ])
    write(tmp_path / "registry" / "awards.csv", [
        {"firm_id": "P1", "source": "ANAC", "date": "2025-01-01", "ref": "a", "value_eur": "10", "cpv": "", "buyer": "", "buyer_country": "IT"},
        {"firm_id": "P2", "source": "TED", "date": "2025-02-01", "ref": "b", "value_eur": "", "cpv": "", "buyer": "", "buyer_country": "IT"}])
    t = Terminal(tmp_path, as_of=AS_OF)
    assert [f.id for f in t.firms] == ["P1", "P3", "P4"]      # two identified Rossi stay apart
    assert t.by_id["P2"].id == "P1" and t.by_id["P1"].awards == 6 and len(t.awards_of("P1")) == 2
    assert t.by_id["P1"].sources == ("ANAC", "TED")
