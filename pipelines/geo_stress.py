"""
Terminal v0 - geopolitical stress test.

1. Trade layer (Eurostat Comext, real data): for every input category in input_categories.csv,
   where Italy imports it from.
     direct share       Italy's imports by partner country
     look-through share intra-EU imports re-attributed to where the EU partner itself sources
                        from outside the EU, in proportion to how much of what it exports it
                        could have imported (extra-EU imports / total exports, capped at 1)

2. Shock simulation, month by month over 12 months, for each company in capacity.csv:
     a block on a set of countries removes their share of each critical input;
     alternative suppliers replace the lost volume linearly over `replace_months`, but only
     up to `replace_ceiling` of it (some inputs have no real alternative at scale);
     the company's stock covers shortfalls for `stock_months` of normal use;
     output each month = the scarcest critical input (no substitution between inputs);
     effective capacity = capacity path (now -> in 12 months) x that output share.
   Reports worst month, months impaired, binding input, and committed demand that
   cannot be delivered because of the shock (net of any shortfall that exists anyway).

Company exposure comes from exposures.csv (which inputs are critical for which company,
optional stock override, optional own origin mix). Without it a company is not stressed.

Usage
  python geo_stress.py fetch --year 2025
  python geo_stress.py run --block CN --duration 6 --capacity out/capacity.csv --exposures exposures.csv
  python geo_stress.py build --capacity out/capacity.csv --exposures exposures.csv   (writes the terminal file)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd
import requests

API = "https://ec.europa.eu/eurostat/api/comext/dissemination/statistics/1.0/data/DS-045409"
EU = ["AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GR", "HR", "HU", "IE", "IT",
      "LT", "LU", "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK"]
REPORTER = "IT"


# --------------------------------------------------------------------------- trade layer

def query(products: list[str], reporters: list[str], year: int, cache: Path) -> pd.DataFrame:
    """Imports (flow 1) and exports (flow 2) by partner, for the given reporters and products."""
    key = cache / f"comext_{year}_{'-'.join(products)}.json"
    if key.exists():
        d = json.loads(key.read_text())
    else:
        params = [("format", "JSON"), ("lang", "EN"), ("freq", "A"), ("indicators", "VALUE_IN_EUROS"),
                  ("time", str(year)), ("flow", "1"), ("flow", "2")]
        params += [("reporter", r) for r in reporters] + [("product", p) for p in products]
        r = requests.get(API, params=params, timeout=180)
        r.raise_for_status()
        d = r.json()
        if "error" in d:
            raise RuntimeError(d["error"])
        cache.mkdir(parents=True, exist_ok=True)
        key.write_text(json.dumps(d))
    dims, sizes = d["id"], d["size"]
    inv = {k: {v: c for c, v in d["dimension"][k]["category"]["index"].items()} for k in dims}
    rows = []
    for flat, val in d["value"].items():
        i, coords = int(flat), {}
        for k, n in zip(reversed(dims), reversed(sizes)):
            coords[k] = inv[k][i % n]
            i //= n
        rows.append({"reporter": coords["reporter"], "partner": coords["partner"], "product": coords["product"],
                     "flow": int(coords["flow"]), "value": float(val)})
    labels = d["dimension"]["partner"]["category"]["label"]
    df = pd.DataFrame(rows)
    df.attrs["labels"] = labels
    return df


def is_country(code: str) -> bool:
    return len(code) == 2 and code.isalpha()


def shares(df: pd.DataFrame) -> pd.DataFrame:
    """Direct and look-through origin shares of Italy's imports for one category."""
    c = df[df["partner"].map(is_country)]
    imp = c[c["flow"] == 1].groupby(["reporter", "partner"])["value"].sum()
    world_exp = df[(df["flow"] == 2) & (df["partner"] == "WORLD")].groupby("reporter")["value"].sum()

    direct = imp.loc[REPORTER] if REPORTER in imp.index.get_level_values(0) else pd.Series(dtype=float)
    total = direct.sum()
    if total <= 0:
        return pd.DataFrame()
    look = direct.copy()
    for p, v in direct.items():
        if p not in EU or p == REPORTER or p not in imp.index.get_level_values(0):
            continue
        p_imp = imp.loc[p]
        extra = p_imp[~p_imp.index.isin(EU)]
        exports = world_exp.get(p, 0.0)
        if extra.sum() <= 0 or exports <= 0:
            continue
        phi = min(1.0, extra.sum() / exports)  # share of p's exports that could be pass-through
        look[p] -= v * phi
        look = look.add(v * phi * extra / extra.sum(), fill_value=0)
    out = pd.DataFrame({"direct_value_eur": direct, "direct_share": direct / total,
                        "lookthrough_share": look / look.sum()}).fillna(0)
    out.index.name = "origin"
    return out.sort_values("lookthrough_share", ascending=False)


def fetch(categories: Path, year: int, cache: Path, out: Path) -> pd.DataFrame:
    cats = pd.read_csv(categories, dtype=str)
    frames, labels = [], {}
    for _, c in cats.iterrows():
        codes = [x.strip() for x in c["cn_codes"].split(";") if x.strip()]
        print(f"fetching {c['category']} ({', '.join(codes)}) ...", flush=True)
        df = query(codes, EU, year, cache)
        labels.update(df.attrs.get("labels", {}))
        s = shares(df)
        if s.empty:
            print(f"  no Italian imports found for {c['category']}")
            continue
        s = s.reset_index()
        s.insert(0, "category", c["category"])
        frames.append(s)
    res = pd.concat(frames, ignore_index=True)
    res["origin_label"] = res["origin"].map(lambda k: labels.get(k, k).split(" (")[0])
    res["year"] = year
    res.to_csv(out, index=False)
    print(f"wrote {out}")
    return res


# --------------------------------------------------------------------------- simulation

def load_exposures(path: Path) -> dict[str, list[dict]]:
    if not path.exists():
        return {}
    e = pd.read_csv(path, dtype=str).fillna("")
    out: dict[str, list[dict]] = {}
    for _, r in e.iterrows():
        if r.get("critical", "1") in ("0", "no", "false"):
            continue
        override = {}
        for part in filter(None, r.get("origin_override", "").split(";")):
            k, v = part.split(":")
            override[k.strip().upper()] = float(v)
        out.setdefault(r["codice_fiscale"].strip().zfill(11), []).append({
            "category": r["category"].strip(),
            "stock_months": float(r["stock_months"]) if r.get("stock_months") else None,
            "origin_override": override or None,
        })
    return out


def simulate(cap_now: float, cap_12: float, committed: float, exposure: list[dict], cats: dict,
             blocked: set[str], duration: int, lookthrough: bool = True, stock_mult: float = 1.0,
             months: int = 12) -> dict:
    """Month-by-month output share and undelivered committed demand. Mirrored in terminal.html."""
    paths = {}
    for e in exposure:
        c = cats.get(e["category"])
        if not c:
            continue
        mix = e["origin_override"] or (c["look"] if lookthrough else c["direct"])
        lost = sum(v for k, v in mix.items() if k in blocked)
        stock = (e["stock_months"] if e["stock_months"] is not None else c["stock_months"]) * stock_mult
        inv, path = stock, []
        for t in range(1, months + 1):
            ramp = min(1.0, (t - 1) / c["replace_months"]) if c["replace_months"] > 0 else 1.0
            replaced = c.get("replace_ceiling", 1.0) * ramp
            avail = 1.0 if t > duration else 1.0 - lost * (1.0 - replaced)
            draw = min(inv, 1.0 - avail)
            inv -= draw
            path.append(avail + draw)
        paths[e["category"]] = path
    output = [min((p[t] for p in paths.values()), default=1.0) for t in range(months)]
    unmet_shock = unmet_base = 0.0
    demand_m = committed / 12
    for t in range(months):
        cap_m = (cap_now + (cap_12 - cap_now) * (t + 1) / 12) / 12
        unmet_base += max(0.0, demand_m - cap_m)
        unmet_shock += max(0.0, demand_m - cap_m * output[t])
    worst = min(range(months), key=lambda t: output[t])
    binding = min(paths, key=lambda k: paths[k][worst]) if paths and output[worst] < 0.999 else ""
    return {"output": output, "worst_output": output[worst], "worst_month": worst + 1,
            "months_impaired": sum(o < 0.999 for o in output), "binding_input": binding,
            "unmet_due_to_shock_eur": unmet_shock - unmet_base, "inputs_exposed": len(paths)}


def load_cats(categories: Path, exposure_csv: Path) -> dict:
    cats = pd.read_csv(categories, dtype=str).set_index("category")
    tx = pd.read_csv(exposure_csv, dtype={"origin": str})
    tx = tx[tx["origin"].notna()]
    out = {}
    for cat, g in tx.groupby("category"):
        out[cat] = {"label": cats.loc[cat, "label"], "replace_months": float(cats.loc[cat, "replace_months"]),
                    "replace_ceiling": float(cats.loc[cat].get("replace_ceiling", 1.0)),
                    "stock_months": float(cats.loc[cat, "stock_months"]),
                    "direct": dict(zip(g["origin"], g["direct_share"])),
                    "look": dict(zip(g["origin"], g["lookthrough_share"])),
                    "labels": dict(zip(g["origin"], g["origin_label"])), "year": int(g["year"].iloc[0])}
    return out


def run(a) -> None:
    cats = load_cats(Path(a.categories), Path(a.trade))
    exp = load_exposures(Path(a.exposures))
    cap = pd.read_csv(a.capacity, dtype={"codice_fiscale": str})
    blocked = {b.upper() for b in a.block}
    rows = []
    for _, r in cap.iterrows():
        cf = str(r["codice_fiscale"]).zfill(11)
        e = exp.get(cf, [])
        if pd.isna(r.get("capacity_now_eur")) or not e:
            rows.append({"name": r["name"], "codice_fiscale": cf,
                         "status": "no revenue" if pd.isna(r.get("capacity_now_eur")) else "no exposure profile"})
            continue
        s = simulate(r["capacity_now_eur"], r["capacity_12m_eur"], r["committed_12m_eur"], e, cats, blocked,
                     a.duration, not a.direct_only, a.stock_mult)
        rows.append({"name": r["name"], "codice_fiscale": cf, "status": "stressed",
                     **{k: v for k, v in s.items() if k != "output"},
                     **{f"m{t + 1:02d}": round(o, 3) for t, o in enumerate(s["output"])}})
    res = pd.DataFrame(rows)
    res.to_csv(a.out, index=False)
    label = ", ".join(sorted(blocked))
    print(f"Scenario: exports from {label} blocked for {a.duration} months "
          f"({'direct' if a.direct_only else 'look-through'} shares, stock x{a.stock_mult})\n")
    cols = ["name", "status", "worst_output", "worst_month", "months_impaired", "binding_input", "unmet_due_to_shock_eur"]
    with pd.option_context("display.float_format", "{:,.2f}".format, "display.width", 180):
        print(res[[c for c in cols if c in res]].to_string(index=False))
    print(f"\nwrote {a.out}")


def build(a) -> None:
    """Bundle trade shares and exposures for terminal.html."""
    cats = load_cats(Path(a.categories), Path(a.trade))
    exp = load_exposures(Path(a.exposures))
    payload = {"kind": "stress_inputs", "categories": cats, "exposures": exp}
    Path(a.out).write_text(json.dumps(payload, indent=1))
    print(f"wrote {a.out}: {len(cats)} input categories, {len(exp)} company exposure profiles")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="download trade data and compute origin shares")
    f.add_argument("--year", type=int, default=2025)
    f.add_argument("--categories", default="input_categories.csv")
    f.add_argument("--cache", default="data/raw/comext")
    f.add_argument("--out", default="out/trade_exposure.csv")
    for name in ("run", "build"):
        s = sub.add_parser(name)
        s.add_argument("--capacity", default="out/capacity.csv")
        s.add_argument("--exposures", default="exposures.csv")
        s.add_argument("--categories", default="input_categories.csv")
        s.add_argument("--trade", default="out/trade_exposure.csv")
    r = sub.choices["run"]
    r.add_argument("--block", nargs="+", required=True, help="ISO country codes, e.g. CN TW")
    r.add_argument("--duration", type=int, default=12, help="months the block lasts")
    r.add_argument("--stock-mult", type=float, default=1.0, help="scale every company's stock cover")
    r.add_argument("--direct-only", action="store_true", help="use direct import shares, no look-through")
    r.add_argument("--out", default="out/stress.csv")
    sub.choices["build"].add_argument("--out", default="out/stress_inputs.json")
    a = ap.parse_args()
    Path("out").mkdir(exist_ok=True)
    if a.cmd == "fetch":
        fetch(Path(a.categories), a.year, Path(a.cache), Path(a.out))
    elif a.cmd == "run":
        run(a)
    else:
        build(a)


if __name__ == "__main__":
    main()
