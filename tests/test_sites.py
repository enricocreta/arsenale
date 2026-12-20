import csv
import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from arsenale.terminal.sites import (Profile, Site, Sites, canonical_region, limits, load_profiles, load_sites,
                                     region_of_province, score, utility)

ROOT = Path(__file__).resolve().parents[1]


def site(**kw) -> Site:
    base = dict(id="X", name="X", region="Lombardia", province="Brescia", comune="", lat=None, lon=None,
                origin="brownfield", ref="", area_ha=50, residential_m=2000, natura2000_m=3000, flood="none",
                seismic_zone=3, substation_km=5, substation_kv=220, rail_km=3, motorway_km=8, water_km=2)
    return Site(**(base | kw))


PROF = Profile("p", "Test plant", ("weapons_ammunition",), "", {"area_ha": 40, "residential_m": 1500, "flood": 1},
               {"residential_m": (2, 3000, 1500), "rail_km": (1, 2, 22), "cluster": (1, 10, 0)})


# ---------------------------------------------------------------- scoring
def test_utility_is_linear_and_clamped():
    assert utility(3000, 3000, 1500) == 1 and utility(1500, 3000, 1500) == 0
    assert utility(2250, 3000, 1500) == pytest.approx(0.5)
    assert utility(12, 2, 22) == pytest.approx(0.5)               # lower is better: good < bad
    assert utility(50, 2, 22) == 0 and utility(None, 2, 22) == 0


def test_score_by_hand():
    s = score(site(residential_m=2250, rail_km=12), PROF, cluster=5)
    # (2 x 0.5 + 1 x 0.5 + 1 x 0.5) / 4 = 50
    assert s.verdict == "possible" and s.score == pytest.approx(50.0)
    assert s.weakest.name == "residential_m" and s.headline == "Weakest: distance from homes, 2,250 m"
    best = score(site(residential_m=4000, rail_km=1), PROF, cluster=12)
    assert best.verdict == "shortlist" and best.score == 100 and best.headline == "Strong on every criterion"


def test_hard_limits_exclude_and_unknowns_need_checking():
    s = score(site(area_ha=30, flood="P3"), PROF, cluster=0)
    assert s.verdict == "excluded" and len(s.reasons) == 2
    assert s.reasons[0] == "Usable area: 30 ha, needs at least 40 ha"
    assert "Flood hazard: P3 (high), needs at most P1 (low)" in s.reasons
    u = score(site(flood=""), PROF, cluster=20)                   # flood layer not loaded
    assert u.verdict == "check" and u.reasons == ["Flood hazard not checked"]
    assert score(site(residential_m=None), PROF, cluster=20).verdict == "check"
    assert score(site(flood="none"), PROF, cluster=0).hard[2].verdict == "pass"


def test_profiles_file_loads_and_rejects_unknown_criteria(tmp_path):
    profiles, shortlist = load_profiles()
    assert set(profiles) == {"energetics", "ammunition", "vehicles", "electronics"} and shortlist == 70
    assert profiles["energetics"].hard["flood"] == 1
    assert "usable area ≥ 40 ha" in limits(profiles["energetics"])
    bad = tmp_path / "p.toml"
    bad.write_text('[profiles.x]\nlabel = "X"\n[profiles.x.hard]\nhelipad = 1\n')
    with pytest.raises(ValueError, match="helipad"):
        load_profiles(bad)


def test_places():
    assert region_of_province("Monza e della Brianza") == "Lombardia"
    assert region_of_province("FORLÌ-CESENA") == "Emilia-Romagna"
    assert region_of_province("Bolzano/Bozen") == "Trentino-Alto Adige"
    assert region_of_province("SU") == "Sardegna" and region_of_province("Narnia") == ""
    assert region_of_province("Valle d'Aosta/Vallée d'Aoste") == "Valle d'Aosta"
    assert canonical_region("Trentino-Alto Adige/Südtirol") == "Trentino-Alto Adige"


def test_sample_sites_load_and_are_marked():
    sites, sample = load_sites(ROOT / "data" / "terminal")
    assert sample and len(sites) >= 20 and all(s.sample for s in sites)
    assert all("fictional" in s.name for s in sites)


def firm(name, province, segs, status=None, report="none", country="IT"):
    return SimpleNamespace(name=name, country=country, role="unverified", fin={"province": province},
                           segments=segs, capacity=SimpleNamespace(status=status) if status else None,
                           report_verdict=report, signals=SimpleNamespace(revenue_eur=None), defence_specialist=True,
                           awards=1)


def test_suppliers_and_demand_join_by_region():
    firms = [firm("A", "Brescia", ("weapons_ammunition",), "full"), firm("B", "Lecco", ("weapons_ammunition",)),
             firm("C", "Roma", ("weapons_ammunition",), report="at_limit"), firm("D", "Milano", ("naval",), "full"),
             firm("E", "Brescia", ("weapons_ammunition",), "full", country="DE")]
    x = Sites([site(id="S1"), site(id="S2", region="Lazio")], {"p": PROF}, firms)
    assert x.cluster("Lombardia", PROF) == 2 and x.cluster("Lazio", PROF) == 1
    assert [f.name for f in x.needs_room(PROF)] == ["A", "C"]
    assert [f.name for f in x.needs_room(PROF, "Lazio")] == ["C"]
    assert x.score(x.by_id["S1"], PROF).cluster == 2
    assert [r.site.id for r in x.screen(PROF, region="Lazio")] == ["S2"]


# ---------------------------------------------------------------- web
def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def test_sites_pages(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from arsenale.registry import SAMPLE_SUPPLIERS, load_registry
    from arsenale.terminal.data import Terminal
    from arsenale.web.app import create_app
    monkeypatch.delenv("ARSENALE_PASSWORD", raising=False)
    base = {"vat": "", "role": "unverified", "categories": "", "size": "", "sources": "ANAC", "evidence": "",
            "lei": "", "parent_name": "", "parent_country": "", "owner_nationality": "", "awards": "3",
            "last_award": "2026-01-01"}
    write(tmp_path / "registry" / "suppliers_PUBLIC.csv", [
        base | {"id": "P1", "name": "Polveri Srl", "country": "IT", "tax_code": "01234567890",
                "segments": "weapons_ammunition"}])
    write(tmp_path / "terminal" / "backlog_IT.csv", [
        {"codice_fiscale": "01234567890", "backlog_eur": "200000000", "committed_12m_eur": "130000000",
         "backlog_high_conf_pct": "0.8", "defense_backlog_pct": "1", "active_contracts": "4"}])
    write(tmp_path / "terminal" / "signals.csv", [
        {"name": "Polveri Srl", "codice_fiscale": "01234567890", "province": "Brescia", "revenue_eur": "100000000",
         "revenue_year": "2025", "headcount": "", "capex_eur": "", "open_production_roles": "",
         "reported_backlog_eur": "", "announced_capacity_eur": "", "announced_capacity_date": ""}])
    rows = [{"id": "w1", "name": "Ex acciaieria", "region": "Lombardia", "province": "Brescia", "comune": "Ghedi",
             "lat": "45.4", "lon": "10.27", "origin": "brownfield", "ref": "way/1", "area_ha": "60",
             "residential_m": "2500", "natura2000_m": "4000", "flood": "none", "seismic_zone": "3",
             "substation_km": "3", "substation_kv": "220", "rail_km": "2", "motorway_km": "5", "water_km": "2",
             "note": ""},
            {"id": "w2", "name": "Area piccola", "region": "Lombardia", "province": "Bergamo", "comune": "",
             "lat": "", "lon": "", "origin": "industrial", "ref": "", "area_ha": "8", "residential_m": "300",
             "natura2000_m": "", "flood": "", "seismic_zone": "", "substation_km": "", "substation_kv": "",
             "rail_km": "", "motorway_km": "", "water_km": "", "note": "Industrial land: occupancy unknown."}]
    write(tmp_path / "terminal" / "sites.csv", rows)
    t = Terminal(tmp_path, as_of=date(2026, 10, 15))
    assert not t.sites.sample and t.by_id["P1"].capacity.status == "saturated"
    c = TestClient(create_app(db_url=f"sqlite:///{tmp_path / 'w.db'}", registry=load_registry(SAMPLE_SUPPLIERS),
                              terminal=t))
    r = c.get("/terminal/sites?profile=energetics")
    assert r.status_code == 200 and "Ex acciaieria" in r.text and "Area piccola" not in r.text   # excluded hidden
    assert "Polveri Srl" in r.text and "Sample sites" not in r.text                              # who needs room
    assert "Area piccola" in c.get("/terminal/sites?profile=energetics&show=all").text
    assert "Area piccola" in c.get("/terminal/sites?profile=electronics").text                   # check data, not hidden
    p = c.get("/terminal/sites/w1?profile=ammunition")
    assert p.status_code == 200 and "openstreetmap.org/way/1" in p.text and "Polveri Srl" in p.text
    assert c.get("/terminal/sites/nope").status_code == 404
    rows = list(csv.DictReader(c.get("/terminal/sites.csv?profile=energetics&show=all").text.splitlines()))
    assert [r["id"] for r in rows] == ["w1", "w2"] and rows[0]["verdict"] == "shortlist" and rows[0]["cluster"] == "1"
    assert rows[1]["verdict"] == "excluded"


# ---------------------------------------------------------------- pipeline
def _sq(lon0, lat0, lon1, lat1):
    return [{"lon": lon0, "lat": lat0}, {"lon": lon1, "lat": lat0}, {"lon": lon1, "lat": lat1},
            {"lon": lon0, "lat": lat1}, {"lon": lon0, "lat": lat0}]


def test_pipeline_end_to_end_on_fake_osm(tmp_path, monkeypatch):
    pytest.importorskip("geopandas")
    sys.path.insert(0, str(ROOT / "pipelines" / "sites"))
    import build_sites as b
    osm = {
        "brownfield": [
            {"type": "way", "id": 1, "tags": {"name": "Ex fonderia"}, "geometry": _sq(10.0, 45.0, 10.01, 45.007)},
            {"type": "way", "id": 2, "tags": {}, "geometry": _sq(10.1, 45.0, 10.101, 45.001)},       # 0.9 ha
            {"type": "way", "id": 3, "tags": {}, "geometry": _sq(10.2, 45.0, 10.21, 45.007)}],       # on a base
        "military": [{"type": "way", "id": 9, "tags": {}, "geometry": _sq(10.19, 44.99, 10.22, 45.02)}],
        "residential": [{"type": "way", "id": 4, "tags": {}, "geometry": _sq(10.0, 45.02, 10.01, 45.025)}],
        "substation": [{"type": "node", "id": 5, "lat": 44.98, "lon": 10.005, "tags": {"voltage": "380000;132000"}},
                       {"type": "node", "id": 6, "lat": 44.999, "lon": 10.005, "tags": {"voltage": "15000"}}],
        "rail": [{"type": "way", "id": 7, "tags": {}, "geometry": [{"lon": 10.03, "lat": 44.9}, {"lon": 10.03, "lat": 45.1}]}],
        "junction": [{"type": "node", "id": 8, "lat": 45.05, "lon": 10.005, "tags": {}}],
        "water": [{"type": "way", "id": 10, "tags": {}, "geometry": [{"lon": 9.9, "lat": 44.99}, {"lon": 10.1, "lat": 44.99}]}],
    }
    cache = tmp_path / "osm"
    for layer, els in osm.items():
        (cache / "IT-25").mkdir(parents=True, exist_ok=True)
        (cache / "IT-25" / f"{layer}.json").write_text(json.dumps({"elements": els}))
    monkeypatch.setattr(b, "CACHE", cache)
    flood = tmp_path / "p2.geojson"
    flood.write_text(json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {},
                     "geometry": {"type": "Polygon", "coordinates": [[[10.008, 44.99], [10.02, 44.99], [10.02, 45.003],
                                                                       [10.008, 45.003], [10.008, 44.99]]]}}]}))
    manual = tmp_path / "manual.csv"
    manual.write_text("name,lat,lon,area_ha,origin,note\nEx caserma Test,45.3,10.5,30,dismissed_military,Demanio list\n")
    out = tmp_path / "sites.csv"
    b.main(["--regions", "IT-25", "--flood-p2", str(flood), "--manual", str(manual), "--out", str(out)])
    with open(out, encoding="utf-8") as fh:
        rows = {r["id"]: r for r in csv.DictReader(fh)}
    assert set(rows) == {"w1", "mex-caserma-test"}               # small and military-adjacent land dropped
    r = rows["w1"]
    assert r["name"] == "Ex fonderia" and r["region"] == "Lombardia" and r["ref"] == "way/1"
    assert float(r["area_ha"]) == pytest.approx(61, abs=3)
    assert float(r["residential_m"]) == pytest.approx(1444, abs=30)      # 0.013° of latitude
    assert float(r["substation_km"]) == pytest.approx(2.22, abs=0.05) and r["substation_kv"] == "380"   # 15 kV ignored
    assert float(r["rail_km"]) == pytest.approx(1.57, abs=0.05)
    assert float(r["water_km"]) == pytest.approx(1.11, abs=0.05)
    assert r["flood"] == "P2" and r["natura2000_m"] == "" and r["seismic_zone"] == ""   # layers not loaded stay blank
    m = rows["mex-caserma-test"]
    assert m["origin"] == "dismissed_military" and m["flood"] == "none" and m["note"] == "Demanio list"
    sites, sample = load_sites(tmp_path)                           # the terminal reads what the pipeline writes
    assert not sample and {s.id for s in sites} == {"w1", "mex-caserma-test"}
