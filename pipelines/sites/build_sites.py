"""Candidate plant sites for the terminal's Sites screen, measured from open data.

    python pipelines/sites/build_sites.py --regions IT-25 IT-45            # Lombardia + Emilia-Romagna
    python pipelines/sites/build_sites.py --regions IT-25 --industrial \\
        --natura2000 Natura2000_end2024.gpkg --flood-p3 P3.shp --flood-p2 P2.shp --flood-p1 P1.shp \\
        --istat Limiti01012025_g --seismic classificazione_sismica.csv --manual data/terminal/sites_manual.csv

Writes data/terminal/sites.csv. Needs `pip install -e '.[sites]'`.

Where the data comes from:

| Layer | Source | How to get it |
|---|---|---|
| candidate land, homes, substations, rail, motorway junctions, rivers | OpenStreetMap, via the Overpass API | fetched by this script, cached in data/raw/osm/ |
| Natura 2000 sites | EEA, Natura 2000 end-of-year GeoPackage | download from the EEA datahub, pass --natura2000 |
| flood hazard | ISPRA, national mosaic of PAI flood hazard areas, one layer per scenario | download from IdroGEO, pass --flood-p3/-p2/-p1 |
| comune, province, region | ISTAT, administrative boundaries (generalised) | unzip, pass the folder as --istat |
| seismic zone | Protezione Civile, seismic classification by comune | CSV with the ISTAT comune code and the zone, pass --seismic |
| former military sites | Agenzia del Demanio / Difesa disposal lists, by hand | --manual CSV: name, lat, lon, area_ha, origin, ref, note |

Candidates are OSM brownfield land (landuse=brownfield), plus industrial land with --industrial. OSM can't
tell a vacant industrial plot from a working factory, so industrial candidates are marked and every one
needs a look before it goes to a buyer. Land inside or touching landuse=military is dropped: the screen
never lists a working base as a site. Former military land comes in only from official disposal lists.

A layer that isn't loaded leaves its column blank, and the terminal shows "check data" rather than
guessing. Distances are measured within the regions fetched: run neighbouring regions together for
sites near a border. Distances beyond 100 km are written as 100.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "terminal" / "sites.csv"
CACHE = ROOT / "data" / "raw" / "osm"
OVERPASS = "https://overpass-api.de/api/interpreter"
METRIC = "EPSG:3035"            # ETRS89 / LAEA Europe: metres, equal area
CAP_M = 100_000
MIN_KV = 132

REGIONS = {
    "IT-21": "Piemonte", "IT-23": "Valle d'Aosta", "IT-25": "Lombardia", "IT-32": "Trentino-Alto Adige",
    "IT-34": "Veneto", "IT-36": "Friuli-Venezia Giulia", "IT-42": "Liguria", "IT-45": "Emilia-Romagna",
    "IT-52": "Toscana", "IT-55": "Umbria", "IT-57": "Marche", "IT-62": "Lazio", "IT-65": "Abruzzo", "IT-67": "Molise",
    "IT-72": "Campania", "IT-75": "Puglia", "IT-77": "Basilicata", "IT-78": "Calabria", "IT-82": "Sicilia",
    "IT-88": "Sardegna",
}
# layer: (Overpass statements, output mode)
LAYERS = {
    "brownfield": ('way["landuse"="brownfield"](area.a);relation["landuse"="brownfield"](area.a);', "geom"),
    "industrial": ('way["landuse"="industrial"](area.a);relation["landuse"="industrial"](area.a);', "geom"),
    "military": ('way["landuse"="military"](area.a);relation["landuse"="military"](area.a);', "geom"),
    "residential": ('way["landuse"="residential"](area.a);relation["landuse"="residential"](area.a);', "geom"),
    "substation": ('nwr["power"="substation"](area.a);', "center"),
    "rail": ('way["railway"="rail"][!"service"](area.a);', "geom"),
    "junction": ('node["highway"="motorway_junction"](area.a);', "body"),
    "water": ('way["waterway"~"^(river|canal)$"](area.a);', "geom"),
}
COLUMNS = ["id", "name", "region", "province", "comune", "lat", "lon", "origin", "ref", "area_ha", "residential_m",
           "natura2000_m", "flood", "seismic_zone", "substation_km", "substation_kv", "rail_km", "motorway_km",
           "water_km", "note"]


# ---------------------------------------------------------------- OSM
def overpass(code: str, layer: str, cache: Path | None = None, refresh: bool = False) -> list[dict]:
    """One layer for one region, from the cache when there is one."""
    f = (cache or CACHE) / code / f"{layer}.json"
    if f.exists() and not refresh:
        return json.loads(f.read_text(encoding="utf-8"))["elements"]
    import requests
    stmts, mode = LAYERS[layer]
    q = f'[out:json][timeout:900];area["ISO3166-2"="{code}"]->.a;({stmts});out {mode};'
    for attempt in range(4):
        r = requests.post(OVERPASS, data={"data": q}, timeout=960,
                          headers={"User-Agent": "arsenale-sites/0.1 (research; contact in repo)"})
        if r.status_code in (429, 504):
            time.sleep(30 * (attempt + 1))
            continue
        r.raise_for_status()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(r.text, encoding="utf-8")
        return r.json()["elements"]
    raise RuntimeError(f"Overpass kept refusing {layer} for {code}; try again later")


def _line(geom: list[dict]):
    from shapely.geometry import LineString
    pts = [(p["lon"], p["lat"]) for p in geom or [] if p]
    return LineString(pts) if len(pts) >= 2 else None


def _polygon_from_way(e: dict):
    from shapely.geometry import Polygon
    pts = [(p["lon"], p["lat"]) for p in e.get("geometry") or [] if p]
    if len(pts) < 4 or pts[0] != pts[-1]:
        return None
    p = Polygon(pts)
    return p if p.is_valid else p.buffer(0)


def _polygon_from_relation(e: dict):
    from shapely.ops import polygonize, unary_union
    outer = [_line(m.get("geometry")) for m in e.get("members", []) if m.get("role") in ("outer", "")]
    inner = [_line(m.get("geometry")) for m in e.get("members", []) if m.get("role") == "inner"]
    shell = unary_union(list(polygonize([x for x in outer if x is not None])))
    if shell.is_empty:
        return None
    holes = unary_union(list(polygonize([x for x in inner if x is not None])))
    return shell.difference(holes) if not holes.is_empty else shell


def kv(tags: dict) -> float | None:
    """Highest voltage on a substation, in kV. OSM writes volts, several separated by ';'."""
    vals = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", tags.get("voltage", ""))]
    return max(vals) / 1000 if vals else None


def to_gdf(elements: list[dict], kind: str):
    """OSM elements to a GeoDataFrame in WGS84. kind: polygon, line or point."""
    import geopandas as gpd
    from shapely.geometry import Point
    rows = []
    for e in elements:
        t = e.get("tags", {})
        g = None
        if kind == "point":
            if e["type"] == "node":
                g = Point(e["lon"], e["lat"])
            elif e.get("center"):
                g = Point(e["center"]["lon"], e["center"]["lat"])
        elif kind == "line" and e["type"] == "way":
            g = _line(e.get("geometry"))
        elif kind == "polygon":
            g = _polygon_from_way(e) if e["type"] == "way" else _polygon_from_relation(e) if e["type"] == "relation" else None
        if g is None or g.is_empty:
            continue
        rows.append({"ref": f"{e['type']}/{e['id']}", "name": t.get("name", ""), "kv": kv(t), "geometry": g})
    return gpd.GeoDataFrame(rows, columns=["ref", "name", "kv", "geometry"], geometry="geometry", crs="EPSG:4326")


# ---------------------------------------------------------------- measuring
def nearest(cands, layer, col: str, scale: float = 1.0):
    """Distance from each candidate to the nearest feature of a layer, divided by scale. Both in METRIC."""
    import geopandas as gpd
    if layer is None:
        return [None] * len(cands)
    if layer.empty:
        return [CAP_M / scale] * len(cands)
    j = gpd.sjoin_nearest(cands[["geometry"]], layer[["geometry"]], how="left", max_distance=CAP_M,
                          distance_col=col)
    d = j.groupby(level=0)[col].min().reindex(cands.index)
    return [CAP_M / scale if v != v or v is None else round(float(v) / scale, 2 if scale > 1 else 0) for v in d]


def flood_class(cands, layers: dict[str, object]) -> list[str]:
    """Highest flood hazard class touching each site; 'none' if outside all loaded layers; '' if none loaded."""
    if not layers:
        return [""] * len(cands)
    out = ["none"] * len(cands)
    for cls in ("P1", "P2", "P3"):          # later (higher) classes overwrite lower ones
        lay = layers.get(cls)
        if lay is None or lay.empty:
            continue
        hit = cands.geometry.apply(lambda g, idx=lay.sindex, geo=lay.geometry: any(
            geo.iloc[i].intersects(g) for i in idx.query(g)))
        for i, h in enumerate(hit):
            if h:
                out[i] = cls
    return out


def measure(cands, residential=None, natura=None, substations=None, rail=None, junctions=None, water=None,
            flood: dict | None = None):
    """Measure every layer for every candidate. All frames in METRIC. Returns a list of dicts."""
    subs = None
    if substations is not None:
        subs = substations[substations["kv"].fillna(0) >= MIN_KV]
    res_m = nearest(cands, residential, "d")
    nat_m = nearest(cands, natura, "d")
    sub_km = nearest(cands, subs, "d", 1000)
    rail_km = nearest(cands, rail, "d", 1000)
    junc_km = nearest(cands, junctions, "d", 1000)
    water_km = nearest(cands, water, "d", 1000)
    sub_kv = [None] * len(cands)
    if subs is not None and not subs.empty:
        import geopandas as gpd
        j = gpd.sjoin_nearest(cands[["geometry"]], subs[["geometry", "kv"]], how="left", max_distance=CAP_M)
        sub_kv = list(j.groupby(level=0)["kv"].max().reindex(cands.index))
    fl = flood_class(cands, flood or {})
    centroids = cands.geometry.centroid.to_crs("EPSG:4326")
    out = []
    for i, (idx, c) in enumerate(cands.iterrows()):
        out.append({
            "area_ha": round(c.geometry.area / 1e4, 1), "residential_m": res_m[i], "natura2000_m": nat_m[i],
            "flood": fl[i], "substation_km": sub_km[i],
            "substation_kv": None if sub_kv[i] is None or sub_kv[i] != sub_kv[i] else round(sub_kv[i]),
            "rail_km": rail_km[i], "motorway_km": junc_km[i], "water_km": water_km[i],
            "lat": round(centroids.iloc[i].y, 5), "lon": round(centroids.iloc[i].x, 5)})
    return out


def candidates(polys, military=None, min_ha: float = 3.0):
    """Candidate land in METRIC: large enough, not touching military land, overlaps merged into the first seen."""
    c = polys[polys.geometry.area >= min_ha * 1e4].copy()
    if military is not None and not military.empty:
        bad = c.geometry.apply(lambda g, idx=military.sindex, geo=military.geometry: any(
            geo.iloc[i].intersects(g) for i in idx.query(g)))
        c = c[~bad]
    c = c.reset_index(drop=True)
    idx, geo, kept = c.sindex, c.geometry, set()
    for i, g in enumerate(geo):                 # brownfield rows come first, so they win over industrial
        if any(j in kept and geo.iloc[j].intersection(g).area > 0.5 * g.area for j in idx.query(g) if j < i):
            continue
        kept.add(i)
    return c.loc[sorted(kept)]


# ---------------------------------------------------------------- places
def admin(cands, istat_dir: Path | None, seismic_csv: Path | None) -> list[dict]:
    """Comune, province, region and seismic zone for each candidate, from ISTAT boundaries."""
    blank = [{"comune": "", "province": "", "region": "", "seismic_zone": None} for _ in range(len(cands))]
    if not istat_dir:
        return blank
    import geopandas as gpd
    shp = {k: next(iter(sorted(Path(istat_dir).rglob(f"{k}*.shp"))), None) for k in ("Com", "ProvCM", "Reg")}
    if not shp["Com"]:
        sys.exit(f"No Com*.shp under {istat_dir}: pass the unzipped ISTAT boundaries folder.")
    com = gpd.read_file(shp["Com"]).to_crs(METRIC)
    prov = gpd.read_file(shp["ProvCM"]).drop(columns="geometry") if shp["ProvCM"] else None
    reg = gpd.read_file(shp["Reg"]).drop(columns="geometry") if shp["Reg"] else None
    zones = {}
    if seismic_csv:
        with open(seismic_csv, newline="", encoding="utf-8-sig") as fh:
            head = fh.readline()
            fh.seek(0)
            rows = list(csv.DictReader(fh, delimiter=";" if head.count(";") > head.count(",") else ","))
        ck = next((k for k in rows[0] if re.search(r"istat|pro_com|codice", k, re.I)), None) if rows else None
        zk = next((k for k in rows[0] if re.search(r"zona|zone", k, re.I)), None) if rows else None
        for r in rows if ck and zk else []:
            m = re.match(r"\s*(\d)", r[zk] or "")
            if m:
                zones[str(r[ck]).strip().zfill(6)] = int(m.group(1))
    pts = gpd.GeoDataFrame(geometry=cands.geometry.representative_point(), crs=METRIC)
    j = gpd.sjoin(pts, com, how="left", predicate="within")
    j = j[~j.index.duplicated()]
    out = []
    for idx in cands.index:
        r = j.loc[idx]
        code = str(r.get("PRO_COM_T") or "").zfill(6) if r.get("PRO_COM_T") == r.get("PRO_COM_T") else ""
        p = prov[prov["COD_UTS"] == r.get("COD_UTS")]["DEN_UTS"] if prov is not None and "COD_UTS" in prov else []
        g = reg[reg["COD_REG"] == r.get("COD_REG")]["DEN_REG"] if reg is not None and "COD_REG" in reg else []
        out.append({"comune": r.get("COMUNE") if isinstance(r.get("COMUNE"), str) else "",
                    "province": p.iloc[0] if len(p) else "", "region": g.iloc[0] if len(g) else "",
                    "seismic_zone": zones.get(code) if zones else None})
    return out


def read_manual(path: Path):
    """Sites added by hand (e.g. former military land on a disposal list), as circles of the stated area."""
    import geopandas as gpd
    from shapely.geometry import Point
    with open(path, newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r.get("lat") and r.get("lon")]
    if not rows:
        return None
    g = gpd.GeoDataFrame(rows, geometry=[Point(float(r["lon"]), float(r["lat"])) for r in rows], crs="EPSG:4326")
    g = g.to_crs(METRIC)
    g["geometry"] = [p.buffer((float(r.get("area_ha") or 1) * 1e4 / 3.14159) ** 0.5) for p, r in zip(g.geometry, rows)]
    return g


def read_layer(path: str | None, bounds=None):
    """A user-supplied layer, cut to the candidates' bounding box (lon/lat), in METRIC."""
    if not path:
        return None
    import geopandas as gpd
    from shapely.geometry import box
    bbox = gpd.GeoSeries([box(*bounds)], crs="EPSG:4326") if bounds is not None else None
    return gpd.read_file(path, bbox=bbox).to_crs(METRIC)


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--regions", nargs="+", required=True, help="ISO 3166-2 region codes, e.g. IT-25 IT-45")
    ap.add_argument("--industrial", action="store_true", help="also take landuse=industrial (occupancy unknown)")
    ap.add_argument("--min-ha", type=float, default=3.0)
    ap.add_argument("--natura2000")
    ap.add_argument("--flood-p3")
    ap.add_argument("--flood-p2")
    ap.add_argument("--flood-p1")
    ap.add_argument("--istat", type=Path)
    ap.add_argument("--seismic", type=Path)
    ap.add_argument("--manual", type=Path)
    ap.add_argument("--refresh", action="store_true", help="fetch OSM again instead of using the cache")
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    import geopandas as gpd
    import pandas as pd
    bad = [r for r in a.regions if r not in REGIONS]
    if bad:
        sys.exit(f"Unknown region code(s) {bad}. Use: {', '.join(f'{k} {v}' for k, v in REGIONS.items())}")

    def layer(name: str, kind: str):
        parts = []
        for code in a.regions:
            print(f"  OSM {name} {code}", file=sys.stderr)
            parts.append(to_gdf(overpass(code, name, refresh=a.refresh), kind).assign(region_code=code))
        g = pd.concat(parts, ignore_index=True) if parts else to_gdf([], kind)
        g = gpd.GeoDataFrame(g, geometry="geometry", crs="EPSG:4326").drop_duplicates("ref")
        return g.to_crs(METRIC).reset_index(drop=True)

    polys = [layer("brownfield", "polygon").assign(origin="brownfield")]
    if a.industrial:
        polys.append(layer("industrial", "polygon").assign(origin="industrial"))
    allp = gpd.GeoDataFrame(pd.concat(polys, ignore_index=True), geometry="geometry", crs=METRIC)
    cands = candidates(allp, layer("military", "polygon"), a.min_ha)
    if a.manual:
        man = read_manual(a.manual)
        if man is not None:
            org = man["origin"].fillna("").replace("", "manual") if "origin" in man else "manual"
            man = man.assign(origin=org, ref="")
            cands = gpd.GeoDataFrame(pd.concat([cands, man], ignore_index=True), geometry="geometry", crs=METRIC)
    cands = cands.reset_index(drop=True)
    print(f"{len(cands)} candidate sites", file=sys.stderr)
    bbox = tuple(cands.to_crs("EPSG:4326").total_bounds) if len(cands) else None
    flood = {k: read_layer(p, bbox) for k, p in (("P3", a.flood_p3), ("P2", a.flood_p2), ("P1", a.flood_p1)) if p}
    m = measure(cands, residential=layer("residential", "polygon"), natura=read_layer(a.natura2000, bbox),
                substations=layer("substation", "point"), rail=layer("rail", "line"),
                junctions=layer("junction", "point"), water=layer("water", "line"), flood=flood)
    places = admin(cands, a.istat, a.seismic)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for (idx, c), mm, pl in zip(cands.iterrows(), m, places):
            origin = c.get("origin") or "manual"
            ref = c.get("ref") if isinstance(c.get("ref"), str) else ""
            sid = (ref.replace("way/", "w").replace("relation/", "r").replace("node/", "n") if ref
                   else "m" + re.sub(r"[^a-z0-9]+", "-", str(c.get("name", idx)).lower()).strip("-"))
            name = c.get("name") if isinstance(c.get("name"), str) and c.get("name") else \
                f"{'Brownfield' if origin == 'brownfield' else 'Industrial land' if origin == 'industrial' else 'Site'}" \
                f"{' in ' + pl['comune'] if pl['comune'] else ''}"
            note = "Industrial land: occupancy unknown, check it is vacant." if origin == "industrial" else \
                (c.get("note") if isinstance(c.get("note"), str) else "")
            code = c.get("region_code") if isinstance(c.get("region_code"), str) else ""
            w.writerow({"id": sid, "name": name, "region": pl["region"] or REGIONS.get(code, ""),
                        "province": pl["province"], "comune": pl["comune"], "origin": origin, "ref": ref,
                        "seismic_zone": pl["seismic_zone"] if pl["seismic_zone"] is not None else "", "note": note,
                        **{k: ("" if v is None else v) for k, v in mm.items()}})
    print(f"wrote {a.out} ({len(cands)} sites)", file=sys.stderr)


if __name__ == "__main__":
    main()
