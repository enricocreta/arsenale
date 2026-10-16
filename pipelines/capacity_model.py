"""
Terminal v0 - capacity module.

Joins the backlog pipeline output (out/company_summary.csv) with company signals
(signals.csv: headcount, open production roles, capex, announced plants, reported backlog)
and estimates, per company:

  capacity_now_eur   revenue / baseline utilization
  committed_12m_eur  demand already sold for the next 12 months
  saturation         committed_12m / capacity_now
  capacity_12m_eur   capacity_now + growth capex + hiring ramp + announced plants
  saturation_12m     committed_12m / capacity_12m

Demand source, best first:
  1. reported backlog (from the annual report / relazione sulla gestione), burned at the
     company's public-contract delivery rate when at least half of that public backlog has
     reliable dates, otherwise spread evenly over --reported-horizon years
  2. public contracts only (ANAC): a FLOOR, because private orders from primes are invisible

The same formulas run in terminal.html so the sliders there match this file.

Usage
  python capacity_model.py --summary out/company_summary.csv --signals signals.csv --out out/capacity.csv
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULTS = {"utilization": 0.80, "maintenance_capex": 0.03, "asset_turnover": 1.5, "hire_productivity": 0.5,
            "reported_horizon": 2.5}  # years over which a reported backlog is delivered when no reliable schedule exists
RELIABLE_SCHEDULE = 0.5  # min share of public backlog with high-confidence dates to trust its delivery rate


def read_any(path: str | Path) -> pd.DataFrame:
    """Read a CSV written either normally or with --excel-it (; separator, , decimals)."""
    head = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[0]
    if head.count(";") > head.count(","):
        return pd.read_csv(path, sep=";", decimal=",", dtype={"codice_fiscale": str})
    return pd.read_csv(path, dtype={"codice_fiscale": str})


def num(df: pd.DataFrame, col: str) -> pd.Series:
    return pd.to_numeric(df[col], errors="coerce") if col in df else pd.Series(np.nan, index=df.index)


def estimate(summary: pd.DataFrame, signals: pd.DataFrame, as_of: pd.Timestamp, p: dict) -> pd.DataFrame:
    for df in (summary, signals):
        df["codice_fiscale"] = df["codice_fiscale"].astype(str).str.strip().str.zfill(11)
    x = summary.merge(signals.drop(columns=["name"], errors="ignore"), on="codice_fiscale", how="left",
                      suffixes=("", "_signal"))

    revenue = num(x, "revenue_eur").fillna(num(x, "revenue_eur_signal"))
    backlog_pub = num(x, "backlog_eur").fillna(0)
    committed_pub = num(x, "committed_12m_eur").fillna(0)
    reported = num(x, "reported_backlog_eur")

    high_conf = num(x, "backlog_high_conf_pct").fillna(0)
    public_rate = committed_pub / backlog_pub.where(backlog_pub > 0)
    burn = public_rate.where(high_conf >= RELIABLE_SCHEDULE).fillna(1 / p["reported_horizon"])
    use_reported = reported.gt(0)
    committed = committed_pub.where(~use_reported, reported * burn)

    capacity = revenue / p["utilization"]
    capex, headcount, roles = num(x, "capex_eur"), num(x, "headcount"), num(x, "open_production_roles")
    capex_add = ((capex - p["maintenance_capex"] * revenue).clip(lower=0) * p["asset_turnover"]).fillna(0)
    hire_add = (roles / headcount.where(headcount > 0) * capacity * p["hire_productivity"]).fillna(0)
    plant_date = pd.to_datetime(x.get("announced_capacity_date"), errors="coerce")
    plant_in_window = plant_date.notna() & (plant_date <= as_of + pd.DateOffset(months=12))
    plant_add = num(x, "announced_capacity_eur").where(plant_in_window).fillna(0)
    capacity_12m = capacity + capex_add + hire_add + plant_add

    missing = capex.isna().astype(int) + roles.isna().astype(int) + headcount.isna().astype(int)
    confidence = np.where(use_reported & (missing == 0), "high",
                 np.where(use_reported | ((high_conf >= 0.5) & (missing <= 1)), "medium", "low"))

    out = pd.DataFrame({
        "name": x["name"], "codice_fiscale": x["codice_fiscale"],
        "input_status": x.get("input_status", pd.Series("verified", index=x.index)).fillna("verified"),
        "revenue_eur": revenue, "backlog_public_eur": backlog_pub, "committed_12m_public_eur": committed_pub,
        "reported_backlog_eur": reported, "headcount": headcount, "open_production_roles": roles,
        "capex_eur": capex, "announced_capacity_eur": num(x, "announced_capacity_eur"),
        "announced_capacity_date": x.get("announced_capacity_date"),
        "backlog_high_conf_pct": high_conf, "defense_backlog_pct": num(x, "defense_backlog_pct"),
        "demand_source": np.where(use_reported, "reported_backlog", "public_contracts_floor"),
        "burn_rate_12m": burn.where(use_reported),
        "burn_source": np.where(~use_reported, "", np.where(high_conf >= RELIABLE_SCHEDULE, "public_schedule", "horizon")),
        "capacity_now_eur": capacity, "committed_12m_eur": committed,
        "saturation": committed / capacity, "spare_eur": capacity - committed,
        "capex_add_eur": capex_add, "hire_add_eur": hire_add, "plant_add_eur": plant_add,
        "capacity_12m_eur": capacity_12m, "saturation_12m": committed / capacity_12m,
        "confidence": confidence, "as_of": as_of.date(),
        **{f"param_{k}": v for k, v in p.items()},
    })
    out.loc[revenue.isna(), ["capacity_now_eur", "saturation", "spare_eur", "capacity_12m_eur", "saturation_12m"]] = np.nan
    out.loc[revenue.isna(), "confidence"] = "no_revenue"
    return out.sort_values("saturation", ascending=False, na_position="last")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", default="out/company_summary.csv")
    ap.add_argument("--signals", default="signals.csv")
    ap.add_argument("--out", default="out/capacity.csv")
    ap.add_argument("--as-of", default=pd.Timestamp.today().strftime("%Y-%m-%d"))
    for k, v in DEFAULTS.items():
        ap.add_argument(f"--{k.replace('_', '-')}", type=float, default=v)
    ap.add_argument("--excel-it", action="store_true", help="also write an Italian-Excel copy (capacity_it.csv)")
    a = ap.parse_args()

    params = {k: getattr(a, k) for k in DEFAULTS}
    res = estimate(read_any(a.summary), read_any(a.signals), pd.Timestamp(a.as_of), params)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    res.to_csv(a.out, index=False)  # terminal.html reads this file
    if a.excel_it:
        res.to_csv(Path(a.out).with_name(Path(a.out).stem + "_it.csv"), index=False, sep=";", decimal=",")

    cols = ["name", "input_status", "demand_source", "capacity_now_eur", "committed_12m_eur",
            "saturation", "capacity_12m_eur", "saturation_12m", "confidence"]
    with pd.option_context("display.float_format", "{:,.2f}".format, "display.width", 180):
        print(res[cols].to_string(index=False))
    print(f"\nwrote {a.out}  ->  open terminal.html and load it")


if __name__ == "__main__":
    main()
