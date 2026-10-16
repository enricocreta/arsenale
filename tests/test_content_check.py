import io

import pytest
from openpyxl import Workbook, load_workbook

from arsenale.content_check import BomError, build_plan, parse_bom, run_audit
from arsenale.content_check.bom import map_headers, parse_number
from arsenale.content_check.report import build_report
from arsenale.content_check.samples import sample_bom
from arsenale.registry import SAMPLE_SUPPLIERS, Registry, Supplier, load_registry, norm_name
from arsenale.rules import AGREEMENT, ELIGIBLE, NON_ELIGIBLE, RESTRICTED, REVIEW, UNKNOWN, load_rules, normalize_country

RULES = load_rules()
REG = load_registry(SAMPLE_SUPPLIERS)


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- parsing
@pytest.mark.parametrize("raw,expected", [
    ("1.234,56", 1234.56), ("1,234.56", 1234.56), ("€ 1.200", 1200.0), ("1200", 1200.0), ("12,5", 12.5),
    (3000, 3000.0), ("", None), ("n/a", None), ("abc", None),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_headers_english_and_italian():
    m = map_headers(["Codice", "Descrizione", "Q.tà", "Prezzo unitario", "Fornitore", "Paese fornitore",
                     "Paese di origine", "Produttore"])
    assert {k: m[k] for k in ("part_number", "description", "quantity", "unit_cost", "supplier", "manufacturer")} == {
        "part_number": 0, "description": 1, "quantity": 2, "unit_cost": 3, "supplier": 4, "manufacturer": 7}
    assert m["supplier_country"] == 5
    assert m["origin"] == 6


def test_header_row_found_below_title_rows_and_total_row_skipped():
    data = xlsx([["Client BOM export"], [], ["Item", "Description", "Qty", "Unit cost"],
                 ["A1", "Bracket", 4, 10], ["A2", "Radio", 1, 1000], ["", "Total", "", 1040]])
    bom = parse_bom(data, "x.xlsx")
    assert [l.extended_cost for l in bom.lines] == [40, 1000]
    assert bom.lines[0].row == 4


def test_csv_with_semicolons_and_italian_numbers():
    data = "Descrizione;Quantità;Costo totale;Fornitore\nTelaio;1;6.000,00;Meccanica Valtrompia Srl\n".encode()
    bom = parse_bom(data, "bom.csv")
    assert bom.lines[0].extended_cost == 6000.0


def test_no_header_is_a_clear_error():
    with pytest.raises(BomError, match="No header row"):
        parse_bom(xlsx([["foo", "bar"], [1, 2]]), "x.xlsx")


def test_wrong_file_type():
    with pytest.raises(BomError):
        parse_bom(b"%PDF-1.4", "bom.pdf")


# ---------------------------------------------------------------- rules and registry
def test_classification():
    assert RULES.classify("IT") == ELIGIBLE
    assert RULES.classify("NO") == ELIGIBLE and RULES.classify("UA") == ELIGIBLE
    assert RULES.classify("CH") == NON_ELIGIBLE  # EFTA but not EEA
    assert RULES.classify("US") == NON_ELIGIBLE
    assert RULES.classify("CA") == AGREEMENT
    assert RULES.classify("CA", frozenset({"CA"})) == ELIGIBLE
    assert RULES.classify("RU") == RESTRICTED
    assert RULES.classify("CN") == REVIEW
    assert RULES.classify(None) == UNKNOWN


def test_country_names():
    assert normalize_country("Germania") == "DE"
    assert normalize_country(" uk ") == "GB" and normalize_country("EL") == "GR"
    assert normalize_country("?") is None


def test_registry_matching_ignores_legal_suffixes():
    assert norm_name("Meccanica Valtrompia S.r.l.") == norm_name("MECCANICA VALTROMPIA SRL")
    m = REG.match("Meccanica Valtrompia S.R.L.")
    assert m.confident and m.supplier.country == "IT"
    assert not REG.match("Totally Unknown Supplier Ltd").confident


# ---------------------------------------------------------------- engine
def sample_audit(**kw):
    return run_audit(parse_bom(sample_bom(), "sample.xlsx"), REG, RULES, product="GCS", **kw)


def test_sample_audit_numbers():
    a = sample_audit()
    t = a.totals
    assert t.total == pytest.approx(55700)
    assert t.confirmed == pytest.approx(33800)          # IT, DE, FR, PL lines
    assert t.best_case == pytest.approx(35000)          # plus the connector kit bought through a distributor
    assert a.status == "fail"                           # best case 62.8% < 65%
    assert 6 in a.review                                # Chinese power supply
    connectors = next(l for l in a.lines if l.row == 13)
    assert connectors.origin_class == UNKNOWN and "distributor" in connectors.question


def test_agreement_switch_moves_the_share():
    assert sample_audit(agreements_on=frozenset({"GB"})).totals.confirmed == pytest.approx(35300)


def test_distributor_with_named_manufacturer_resolves_to_manufacturer():
    laptop = next(l for l in sample_audit().lines if l.row == 2)
    assert laptop.country == "DE" and laptop.origin_source == "manufacturer_registry"


def test_declared_origin_wins_and_conflict_is_flagged():
    data = xlsx([["Description", "Cost", "Manufacturer", "Country of origin"],
                 ["Display", 4000, "Bayern Displays GmbH", "China"]])
    l = run_audit(parse_bom(data, "x.xlsx"), REG, RULES).lines[0]
    assert l.country == "CN" and l.origin_source == "declared" and "conflict" in l.flags


def test_supplier_country_alone_is_weak():
    data = xlsx([["Description", "Cost", "Supplier", "Supplier country"], ["Bracket", 100, "Unlisted Srl", "Italy"]])
    a = run_audit(parse_bom(data, "x.xlsx"), REG, RULES)
    l = a.lines[0]
    assert l.origin_class == ELIGIBLE and l.confidence == "low"
    assert a.totals.confirmed == 0 and a.totals.likely == 100


def test_restricted_origin_fails_whatever_the_share():
    data = xlsx([["Description", "Cost", "Country of origin"], ["Frame", 9900, "Italy"], ["Sensor", 100, "Russia"]])
    a = run_audit(parse_bom(data, "x.xlsx"), REG, RULES)
    assert a.totals.share(a.totals.confirmed) == pytest.approx(0.99)
    assert a.status == "fail" and a.restricted == [3]


# ---------------------------------------------------------------- plan
def test_plan_takes_the_fast_swaps_not_the_radio():
    a = sample_audit()
    p = build_plan(a, REG, RULES)
    rows = [s.row for s in p.steps]
    assert 3 not in rows                     # the radio needs 12 months of requalification
    assert p.reaches_threshold and p.longest_requal_months <= 3
    assert p.steps[-1].confirmed_share_after >= RULES.threshold


def test_margin_pulls_in_more_swaps():
    a = sample_audit()
    assert len(build_plan(a, REG, RULES, margin=0.03).steps) > len(build_plan(a, REG, RULES).steps)


def test_restricted_line_is_always_swapped():
    data = xlsx([["Description", "Cost", "Category", "Country of origin"],
                 ["Frame", 9900, "machined_parts", "Italy"], ["Power supply", 100, "power_electronics", "Belarus"]])
    a = run_audit(parse_bom(data, "x.xlsx"), REG, RULES)
    p = build_plan(a, REG, RULES)
    assert [s.row for s in p.steps] == [3]


def test_no_substitute_is_reported():
    data = xlsx([["Description", "Cost", "Category", "Country of origin"], ["Thing", 1000, "nonexistent", "US"]])
    a = run_audit(parse_bom(data, "x.xlsx"), REG, RULES)
    p = build_plan(a, REG, RULES)
    assert not p.reaches_threshold and p.no_substitute == [2]


# ---------------------------------------------------------------- report
def test_report_has_all_sheets():
    a = sample_audit()
    p = build_plan(a, REG, RULES, margin=0.03)
    wb = load_workbook(io.BytesIO(build_report(a.to_dict(), p.to_dict(), "test")))
    assert wb.sheetnames == ["Summary", "Bill of materials", "Plan", "All candidates", "Questions for the client"]
    assert wb["Questions for the client"].max_row == 2   # one question: the distributor line


# ---------------------------------------------------------------- public-record suppliers
def public_registry(**over):
    base = dict(id="P1", name="Ottica Lariana Srl", vat="IT12345678901", country="IT", role="unverified",
                categories=("optics",), certifications=(), capacity="unknown", lead_time_weeks=None)
    sups = [Supplier(**(base | over)),
            Supplier(id="P2", name="Lens Works GmbH", vat=None, country="DE", role="unverified",
                     categories=("optics",), certifications=(), capacity="unknown", lead_time_weeks=None,
                     parent_name="Optics Holdings Inc", parent_country="US"),
            Supplier(id="P3", name="Lens Works GmbH", vat=None, country="AT", role="unverified",
                     categories=("optics",), certifications=(), capacity="unknown", lead_time_weeks=None)]
    return Registry(sups, list(REG.categories.values()), source="test")


def test_public_record_supplier_is_a_lead_not_a_confirmation():
    reg = public_registry()
    data = xlsx([["Description", "Cost", "Supplier"], ["Camera", 1000, "OTTICA LARIANA S.R.L."]])
    a = run_audit(parse_bom(data, "x.xlsx"), reg, RULES)
    l = a.lines[0]
    assert l.country == "IT" and l.confidence == "low" and l.origin_source == "supplier_public_record"
    assert "manufacture" in l.question
    assert a.totals.confirmed == 0 and a.totals.likely == 1000


def test_same_name_in_two_countries_is_not_guessed():
    m = public_registry().match("Lens Works GmbH")
    assert m.supplier is None and m.method == "ambiguous" and len(m.candidates) == 2


def test_foreign_parent_is_flagged_and_excluded_from_substitutes():
    reg = public_registry()
    reg2 = Registry([s for s in reg.suppliers if s.country != "AT"], list(reg.categories.values()))
    data = xlsx([["Description", "Cost", "Manufacturer"], ["Lens", 500, "Lens Works GmbH"]])
    l = run_audit(parse_bom(data, "x.xlsx"), reg2, RULES).lines[0]
    assert "foreign_control" in l.flags and "US" in l.note
    assert [s.id for s in reg2.substitutes("optics", RULES.eligible)] == ["P1"]


def test_country_hint_resolves_same_name():
    m = public_registry().match("Lens Works GmbH", country="AT")
    assert m.confident and m.supplier.id == "P3"
