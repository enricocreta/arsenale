"""Terminal screens: supplier search, firm page, stress test, the client's own supplier lists."""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from ..content_check.bom import BomError
from ..db import delete_list, get_list, recent_lists, save_list
from ..registry import Registry, Supplier
from ..rules import Rules
from ..terminal.data import MILITARY, SEGMENT_LABELS, Firm, Terminal
from ..terminal.invest import NEED_LABELS, OWNER_LABELS, SIZE_BANDS, SIZE_LABELS
from ..terminal.lists import match_list, parse_list
from ..terminal.model import DEFAULTS, capacity
from . import charts

PAGE = 50
DEFAULT_BLOCK = frozenset({"CN"})
DEFAULT_DURATION = 6
REPORT_LABELS = {"full": "Full", "at_limit": "At its limit", "room": "Has room", "room_coming": "Room coming",
                 "unclear": "Unclear", "none": "Not read"}
STATUS_LABELS = {"saturated": "Saturated", "full": "Full", "tight": "Tight", "room": "Has room",
                 "expanding": "Expanding", "check": "Check data", "unknown": "Unknown"}
MAX_LIST = 5 * 1024 * 1024


def quarter(d: str) -> str:
    return f"{d[:4]} Q{(int(d[5:7]) - 1) // 3 + 1}" if len(d) >= 7 and d[:4].isdigit() else ""


def demand_stats(t: Terminal, f: Firm, since: str = "2024-01-01") -> dict:
    aw = [a for a in t.awards_of(f.id) if a.date >= since]
    return {"n": len(aw), "value": sum(a.value_eur or 0 for a in aw), "unvalued": sum(1 for a in aw if not a.value_eur)}


def quarterly(t: Terminal, f: Firm, as_of: date) -> tuple[list[tuple[str, float, str]], str]:
    """Award value by quarter, or award count when most awards publish no value."""
    by: dict[str, list] = defaultdict(list)
    for a in t.awards_of(f.id):
        by[quarter(a.date)].append(a)
    pts = []
    y, q = 2024, 1
    end = (as_of.year, (as_of.month - 1) // 3 + 1)
    while (y, q) <= end:
        k = f"{y} Q{q}"
        aw = by.get(k, [])
        v = sum(a.value_eur or 0 for a in aw)
        nv = sum(1 for a in aw if not a.value_eur)
        tip = f"{k}: {len(aw)} award{'s' if len(aw) != 1 else ''}, {charts.eur_short(v)}"
        if nv:
            tip += f" ({nv} without a published value)"
        pts.append((f"Q{q} {str(y)[2:]}" if q == 1 or len(pts) == 0 else f"Q{q}", v, tip, len(aw)))
        q += 1
        if q == 5:
            y, q = y + 1, 1
    aw_all = [a for a in t.awards_of(f.id) if a.date >= "2024"]
    by_count = sum(1 for a in aw_all if not a.value_eur) > len(aw_all) / 2
    if by_count:
        return [(lab, n, tip) for lab, _, tip, n in pts], "count"
    return [(lab, v, tip) for lab, v, tip, _ in pts], "value"


def register(app: FastAPI, tpl: Jinja2Templates, t: Terminal, rules: Rules, registry: Registry, sm) -> None:
    env = tpl.env
    env.globals.update(segment_labels=SEGMENT_LABELS, status_labels=STATUS_LABELS, report_labels=REPORT_LABELS, charts=charts,
                       military=MILITARY, terminal_cats=t.cats, owner_labels=OWNER_LABELS, need_labels=NEED_LABELS,
                       size_labels=SIZE_LABELS)
    env.filters["short"] = charts.eur_short
    env.filters["top_origins"] = lambda mix, n=3: ", ".join(
        f"{k} {v * 100:.0f}%" for k, v in sorted(mix.items(), key=lambda x: -x[1])[:n])
    cat_labels = {k: v.label for k, v in registry.categories.items() if k != "other"}
    # supplier lists are matched against the terminal's own firms, so every match has a firm page
    firm_index = Registry([Supplier(id=f.id, name=f.name, vat=f.vat or None, country=f.country, role=f.role,
                                    categories=f.categories, certifications=(), capacity="unknown",
                                    lead_time_weeks=None) for f in t.firms], list(registry.categories.values()),
                          source="terminal")

    def scenario(block: list[str] | None, duration: int | None, lookthrough: str | None) -> dict:
        b = frozenset(x.upper() for x in (block or []) if x) or DEFAULT_BLOCK
        d = max(1, min(12, duration or DEFAULT_DURATION))
        lt = lookthrough != "0"
        names = {k: lab for k, lab, _ in t.origins(40)}
        return {"block": b, "duration": d, "lookthrough": lt,
                "label": f"{' and '.join(names.get(x, x) for x in sorted(b))} "
                         f"{'stop' if len(b) > 1 else 'stops'} shipping for {d} month{'s' if d > 1 else ''}"}

    def picker() -> list[tuple[str, str]]:
        eu = rules.eligible
        return [(k, lab) for k, lab, _ in t.origins(40) if k not in eu][:14]

    def rows_for(firms: list[Firm], sc: dict) -> list[dict]:
        st = dict((f.id, s) for f, s in t.stress(sc["block"], sc["duration"], sc["lookthrough"], firms=firms))
        return [{"f": f, "d": demand_stats(t, f), "s": st.get(f.id)} for f in firms]

    def filters(request: Request) -> dict:
        q = request.query_params
        return {k: q.get(k, "") for k in ("q", "category", "segment", "country", "status", "report", "control",
                                            "specialist")}

    def run_search(fl: dict) -> list[Firm]:
        return t.search(q=fl["q"], category=fl["category"], segment=fl["segment"], country=fl["country"],
                        status=fl["status"], report=fl["report"], control=fl["control"], specialist=fl["specialist"] == "1", rules=rules)

    base_ctx = lambda: {"section": "terminal", "cov": t.coverage(), "registry_size": len(t.firms), "cat_labels": cat_labels,  # noqa: E731
                        "countries": t.countries(), "as_of": t.as_of}

    # ---------------------------------------------------------------- search
    @app.get("/terminal", response_class=HTMLResponse)
    def search(request: Request, page: int = 1, block: list[str] = Query(default=[]), duration: int | None = None):
        fl = filters(request)
        found = run_search(fl)
        page = max(1, page)
        sc = scenario(block, duration, None)
        rows = rows_for(found[(page - 1) * PAGE: page * PAGE], sc)
        counts = defaultdict(int)
        for f in found:
            counts[f.capacity.status if f.capacity else "unknown"] += 1
        qs = urlencode([(k, v) for k, v in fl.items() if v] + [("block", b) for b in sorted(sc["block"])]
                       + [("duration", sc["duration"])])
        return tpl.TemplateResponse(request, "terminal/search.html", base_ctx() | {
            "fl": fl, "rows": rows, "total": len(found), "page": page, "pages": (len(found) - 1) // PAGE + 1,
            "qs": qs, "counts": counts, "sc": sc, "picker": picker()})

    @app.get("/terminal/export.csv")
    def export(request: Request, block: list[str] = Query(default=[]), duration: int | None = None):
        found = run_search(filters(request))
        return csv_response(found, "arsenale_suppliers.csv", sc=scenario(block, duration, None))

    def csv_response(found: list[Firm], name: str, extra: dict | None = None, sc: dict | None = None) -> Response:
        sc = sc or scenario(None, None, None)
        st = dict((f.id, s) for f, s in t.stress(sc["block"], sc["duration"], True, firms=found))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "name", "country", "vat", "tax_code", "segments", "categories", "awards_since_2024",
                    "awarded_value_eur", "public_backlog_eur", "revenue_eur", "committed_12m_eur", "saturation_now",
                    "saturation_12m", "capacity_status", "control_country", "parent",
                    f"worst_output_{'_'.join(sorted(sc['block']))}_{sc['duration']}m",
                    "binding_input", "exposure_source", "sources"] + list((extra or {}).get("cols", [])))
        for f in found:
            d, s, c = demand_stats(t, f), st.get(f.id), f.capacity
            w.writerow([f.id, f.name, f.country, f.vat, f.tax_code, ";".join(f.segments), ";".join(f.categories),
                        d["n"], round(d["value"]), round(f.backlog.backlog_eur) if f.backlog else "",
                        f.signals.revenue_eur or "", round(c.committed_12m_eur) if c else "",
                        round(c.saturation, 3) if c and c.saturation is not None else "",
                        round(c.saturation_12m, 3) if c and c.saturation_12m is not None else "",
                        c.status if c else "unknown", f.control_country or "", f.parent_name,
                        round(s.worst_output, 3) if s else "", s.binding_input if s else "", f.exposure_source,
                        ";".join(f.sources)] + list((extra or {}).get("vals", {}).get(f.id, [])))
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---------------------------------------------------------------- firm
    @app.get("/terminal/firms/{firm_id}", response_class=HTMLResponse)
    def firm(request: Request, firm_id: str, block: list[str] = Query(default=[]), duration: int | None = None,
             lookthrough: str | None = None, utilization: float | None = None, horizon: float | None = None):
        f = t.by_id.get(firm_id)
        if not f:
            raise HTTPException(404, "No firm with that id.")
        params = {}
        if utilization:
            params["utilization"] = max(0.3, min(1.0, utilization / 100))
        if horizon:
            params["reported_horizon"] = max(0.5, min(10.0, horizon))
        cap = capacity(f.signals, f.backlog, t.as_of, params) if params else f.capacity
        sc = scenario(block, duration, lookthrough)
        from ..terminal.model import simulate
        s = simulate(f.exposures, t.cats, set(sc["block"]), sc["duration"], cap, sc["lookthrough"]) \
            if f.exposures else None
        aw = t.awards_of(f.id)
        return tpl.TemplateResponse(request, "terminal/firm.html", base_ctx() | {
            "f": f, "cap": cap, "params": DEFAULTS | params, "sc": sc, "s": s, "picker": picker(),
            "awards": aw[:12], "n_awards": len(aw), "d": demand_stats(t, f), "q": quarterly(t, f, t.as_of)[0], "q_metric": quarterly(t, f, t.as_of)[1],
            "contracts": t.contracts_of(f)[:10], "eligible": rules.eligible, "inv": t.investor(f, rules.eligible),
            "alts": [{"f": g, "score": sc_, "d": demand_stats(t, g)} for g, sc_ in t.alternatives(f, rules.eligible)],
            "open_tenders": t.tenders_for(f, rules.eligible)[:8], "n_open_tenders": len(t.tenders_for(f, rules.eligible))})

    # ---------------------------------------------------------------- open tenders
    WINDOWS = {"14": 14, "30": 30, "90": 90}

    def tender_filters(request: Request) -> dict:
        q = request.query_params
        return {k: q.get(k, "") for k in ("q", "country", "within", "show", "directive", "bidder")}

    def run_tenders(fl: dict) -> list[dict]:
        ql = fl["q"].lower().strip()
        days = WINDOWS.get(fl["within"])
        out = []
        for x in t.tenders:
            noise = x.broad or x.standing(t.as_of)
            if noise and fl["show"] != "all":
                continue
            if fl["country"] and x.buyer_country != fl["country"]:
                continue
            if days is not None and x.days_left(t.as_of) > days:
                continue
            if fl["directive"] == "1" and not x.defence_directive:
                continue
            if ql and ql not in f"{x.title} {x.subject} {x.buyer}".lower():
                continue
            b = t.bidders(x, rules.eligible)
            mine = [r for r in b if r[0].country == fl["bidder"]] if fl["bidder"] else b
            if fl["bidder"] and not mine:
                continue
            out.append({"x": x, "n": len(b), "mine": len(mine), "noise": noise,
                        "room": sum(1 for r in mine if r[0].capacity and r[0].capacity.status in ("room", "expanding"))})
        return out

    @app.get("/terminal/tenders", response_class=HTMLResponse)
    def tenders(request: Request, page: int = 1):
        fl = tender_filters(request)
        found = run_tenders(fl)
        page = max(1, page)
        qs = urlencode([(k, v) for k, v in fl.items() if v])
        countries = sorted({x.buyer_country for x in t.tenders if x.buyer_country})
        return tpl.TemplateResponse(request, "terminal/tenders.html", base_ctx() | {
            "fl": fl, "rows": found[(page - 1) * PAGE: page * PAGE], "total": len(found), "page": page,
            "pages": (len(found) - 1) // PAGE + 1, "qs": qs, "buyer_countries": countries,
            "n_all": len(t.tenders), "n_noise": sum(1 for x in t.tenders if x.broad or x.standing(t.as_of))})

    @app.get("/terminal/tenders/{ref}", response_class=HTMLResponse)
    def tender(request: Request, ref: str, bidder: str = "", room: str = ""):
        x = t.tender(ref)
        if not x:
            raise HTTPException(404, "No open tender with that reference. It may have closed.")
        b = t.bidders(x, rules.eligible)
        rows = [r for r in b if (not bidder or r[0].country == bidder)
                and (room != "1" or (r[0].capacity and r[0].capacity.status in ("room", "expanding")))]
        by_cc: dict[str, int] = defaultdict(int)
        for r in b:
            by_cc[r[0].country] += 1
        return tpl.TemplateResponse(request, "terminal/tender.html", base_ctx() | {
            "x": x, "rows": rows[:60], "n_rows": len(rows), "n": len(b), "fl": {"bidder": bidder, "room": room},
            "by_cc": sorted(by_cc.items(), key=lambda kv: -kv[1]), "w": t.tender_weights(x)})

    # ---------------------------------------------------------------- investor screen
    NEED_RANK = {"high": 0, "medium": 1, "low": 2, "thin": 3}

    def inv_filters(request: Request) -> dict:
        q = request.query_params
        fl = {k: q.get(k, "") for k in ("q", "segment", "owner", "size", "need", "specialist", "control", "fit",
                                         "accounts")}
        fl["country"] = q.get("country", "IT")          # the screen starts on Italy; "" shows every country
        return fl

    def run_invest(fl: dict) -> list[tuple[Firm, dict]]:
        ql = fl["q"].lower().strip()
        out = []
        for f in t.firms:
            if f.role == "distributor":
                continue
            if fl["country"] and f.country != fl["country"]:
                continue
            if fl["segment"] and fl["segment"] not in f.segments:
                continue
            if fl["specialist"] == "1" and not f.defence_specialist:
                continue
            if fl["control"] == "eligible" and f.control_country and f.control_country not in rules.eligible:
                continue
            if ql and ql not in f.name.lower() and ql != f.tax_code:
                continue
            if fl["accounts"] != "all" and not f.signals.revenue_eur:
                continue
            p = t.investor(f, rules.eligible)
            if fl["owner"] and p["owner_kind"] != fl["owner"]:
                continue
            if fl["size"] and p["size"] != fl["size"]:
                continue
            if fl["need"] and p["need"].level != fl["need"]:
                continue
            if fl["fit"] == "1" and not p["fit"]:
                continue
            out.append((f, p))
        out.sort(key=lambda x: (NEED_RANK[x[1]["need"].level], -x[1]["need"].score, -x[1]["need"].evidence,
                                -(x[1]["fin"]["revenue"] or 0)))
        return out

    def inv_qs(fl: dict) -> str:
        return urlencode([(k, v) for k, v in fl.items() if v or k == "country"])

    @app.get("/terminal/invest", response_class=HTMLResponse)
    def invest(request: Request, page: int = 1):
        fl = inv_filters(request)
        found = run_invest(fl)
        page = max(1, page)
        counts = defaultdict(int)
        for _, p in found:
            counts[p["need"].level] += 1
        return tpl.TemplateResponse(request, "terminal/invest.html", base_ctx() | {
            "fl": fl, "rows": found[(page - 1) * PAGE: page * PAGE], "total": len(found), "page": page,
            "pages": (len(found) - 1) // PAGE + 1, "qs": inv_qs(fl), "counts": counts,
            "n_fit": sum(1 for _, p in found if p["fit"]), "medians": t.capex_medians})

    @app.get("/terminal/invest.csv")
    def invest_csv(request: Request):
        found = run_invest(inv_filters(request))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "name", "country", "province", "tax_code", "segments", "owner_type", "owner", "owner_country",
                    "fits_minority_investor", "revenue_eur", "revenue_year", "revenue_growth", "ebitda_margin",
                    "net_debt_to_ebitda", "headcount", "order_book_years", "capacity_status", "capex_to_revenue",
                    "awards_12m", "awards_prev_12m", "awarded_value_12m_eur", "public_book_to_bill",
                    "top_customer_group", "top_customer_share", "capital_need", "capital_need_score", "reasons", "risks"])
        for f, p in found:
            fin, m, cu, n = p["fin"], p["mom"], p["cust"], p["need"]
            book = f.signals.reported_backlog_eur or (f.backlog.backlog_eur if f.backlog else None)
            r3 = lambda v: round(v, 3) if v is not None else ""  # noqa: E731
            w.writerow([f.id, f.name, f.country, fin["province"], f.tax_code, ";".join(f.segments),
                        OWNER_LABELS[p["owner_kind"]], p["owner"], p["owner_cc"], "yes" if p["fit"] else "",
                        fin["revenue"] or "", fin["year"] or "", r3(fin["growth"]), r3(fin["margin"]),
                        r3(fin["leverage"]), fin["headcount"] or "",
                        r3(book / fin["revenue"]) if book and fin["revenue"] else "",
                        f.capacity.status if f.capacity else "unknown", r3(fin["capex_ratio"]), m["n_12m"],
                        m["n_prev"], round(m["value_12m"]) or "", r3(p["book_to_bill"]),
                        cu["groups"][0][0] if cu["groups"] else "", r3(cu["top_share"]), n.label, n.score,
                        " | ".join(x for _, x in n.reasons), " | ".join(p["risks"])])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="arsenale_investor_screen.csv"'})

    def sheet_ctx(firms: list[Firm]) -> list[dict]:
        sc = scenario(["CN"], 6, None)
        st = dict((f.id, s) for f, s in t.stress(sc["block"], sc["duration"], True, firms=firms))
        out = []
        for f in firms:
            aw = t.awards_of(f.id)
            out.append({"f": f, "p": t.investor(f, rules.eligible), "s": st.get(f.id), "d": demand_stats(t, f),
                        "q": quarterly(t, f, t.as_of), "contracts": t.contracts_of(f)[:4],
                        "buyers": _top_buyers(aw)})
        return out

    def _top_buyers(aw) -> list[tuple[str, int]]:
        c: dict[str, int] = defaultdict(int)
        for a in aw:
            if a.date >= "2024" and a.buyer:
                c[a.buyer.strip()] += 1
        return sorted(c.items(), key=lambda x: -x[1])[:4]

    @app.get("/terminal/firms/{firm_id}/sheet", response_class=HTMLResponse)
    def sheet(request: Request, firm_id: str):
        f = t.by_id.get(firm_id)
        if not f:
            raise HTTPException(404, "No firm with that id.")
        return tpl.TemplateResponse(request, "terminal/sheets.html", base_ctx() | {
            "sheets": sheet_ctx([f]), "title": f.name, "back": f"/terminal/firms/{f.id}"})

    @app.get("/terminal/invest/sheets", response_class=HTMLResponse)
    def sheets(request: Request, n: int = 20, ids: str = ""):
        if ids:
            firms = [t.by_id[i] for i in ids.split(",") if i in t.by_id][:50]
        else:
            firms = [f for f, _ in run_invest(inv_filters(request))][:max(1, min(50, n))]
        fl = inv_filters(request)
        return tpl.TemplateResponse(request, "terminal/sheets.html", base_ctx() | {
            "sheets": sheet_ctx(firms), "title": f"{len(firms)} tear sheets",
            "back": "/terminal/invest?" + inv_qs(fl)})

    # ---------------------------------------------------------------- stress
    @app.get("/terminal/stress", response_class=HTMLResponse)
    def stress(request: Request, block: list[str] = Query(default=[]), duration: int | None = None,
               lookthrough: str | None = None, segment: str = "", country: str = "", specialist: str = "",
               list_id: str = Query(default="", alias="list"), page: int = 1):
        sc = scenario(block, duration, lookthrough)
        pool = None
        lst = None
        if list_id:
            lst = get_list(sm, list_id)
            if lst:
                ids = {r["firm_id"] for r in lst.rows if r.get("firm_id")}
                pool = [f for f in t.firms if f.id in ids]
        if pool is None:
            pool = [f for f in t.firms if f.role != "distributor"]
        if segment:
            pool = [f for f in pool if segment in f.segments]
        if country:
            pool = [f for f in pool if f.country == country]
        if specialist == "1":
            pool = [f for f in pool if f.defence_specialist]
        res = t.stress(sc["block"], sc["duration"], sc["lookthrough"], firms=pool)
        hit = [(f, s) for f, s in res if s.worst_output < 0.999]
        hit.sort(key=lambda x: (x[1].worst_output, -x[1].months_impaired, -(x[1].unmet_due_to_shock_eur or 0)))
        bands = [("Below 50%", sum(1 for _, s in hit if s.worst_output < 0.5)),
                 ("50–80%", sum(1 for _, s in hit if 0.5 <= s.worst_output < 0.8)),
                 ("80–99%", sum(1 for _, s in hit if s.worst_output >= 0.8)),
                 ("Unaffected", len(res) - len(hit))]
        binding = defaultdict(int)
        for _, s in hit:
            binding[s.binding_input] += 1
        inputs = []
        for c in t.cats.values():
            mix = c.lookthrough if sc["lookthrough"] else c.direct
            lost = sum(v for k, v in mix.items() if k in sc["block"])
            inputs.append({"c": c, "lost": lost, "top": sorted(mix.items(), key=lambda x: -x[1])[:4]})
        inputs.sort(key=lambda x: -x["lost"])
        page = max(1, page)
        undeliverable = sum(s.unmet_due_to_shock_eur or 0 for _, s in hit)
        brief = scenario_brief(res, hit, sc)
        qs = urlencode([("block", b) for b in sorted(sc["block"])] + [
            ("duration", sc["duration"]), ("lookthrough", "1" if sc["lookthrough"] else "0"),
            ("segment", segment), ("country", country), ("specialist", specialist), ("list", list_id)])
        return tpl.TemplateResponse(request, "terminal/stress.html", base_ctx() | {
            "sc": sc, "picker": picker(), "res_n": len(res), "pool_n": len(pool), "hit": hit[(page - 1) * PAGE: page * PAGE],
            "hit_n": len(hit), "bands": bands, "binding": sorted(binding.items(), key=lambda x: -x[1]),
            "inputs": inputs, "segment": segment, "country": country, "specialist": specialist, "lst": lst,
            "page": page, "pages": max(1, (len(hit) - 1) // PAGE + 1), "qs": qs, "undeliverable": undeliverable,
            "with_cap": sum(1 for _, s in hit if s.unmet_due_to_shock_eur is not None), "brief": brief})

    def scenario_brief(res, hit, sc) -> dict:
        """The numbers behind the headline: what binds, which segments, who slips most, how solid it is."""
        import statistics
        segs = []
        for seg in ("military_electronics", "military_vehicles", "naval", "aerospace", "weapons_ammunition",
                    "mro_military", "electronics_telecom", "computing", "instruments_optics", "machinery"):
            pool = [(f, s_) for f, s_ in res if seg in f.segments]
            if not pool:
                continue
            h = [s_ for _, s_ in pool if s_.worst_output < 0.999]
            segs.append({"seg": seg, "n": len(pool), "hit": len(h),
                         "median": statistics.median([s_.worst_output for s_ in h]) if h else 1.0,
                         "months": statistics.median([s_.months_impaired for s_ in h]) if h else 0})
        segs.sort(key=lambda x: (-(x["hit"] / x["n"]), x["median"]))
        binding = defaultdict(int)
        for _, s_ in hit:
            binding[s_.binding_input] += 1
        slip = sorted([(f, s_) for f, s_ in hit if s_.unmet_due_to_shock_eur], key=lambda x: -x[1].unmet_due_to_shock_eur)
        reviewed = [(f, s_) for f, s_ in res if f.report]
        inferred = sum(1 for f, _ in hit if f.exposure_source == "inferred")
        worst = [s_.worst_output for _, s_ in hit]
        spread = (max(worst) - min(worst)) if worst else 0
        used = {e.category for f, _ in res for e in f.exposures}
        top_used = None
        for c in t.cats.values():
            if c.id in used:
                lost = sum(v for k, v in (c.lookthrough if sc["lookthrough"] else c.direct).items() if k in sc["block"])
                if top_used is None or lost > top_used[1]:
                    top_used = (c, lost)
        return {"top_used": top_used, "segs": segs, "binding": sorted(binding.items(), key=lambda x: -x[1])[:4], "slip": slip[:8],
                "reviewed": sorted(reviewed, key=lambda x: x[1].worst_output), "inferred": inferred,
                "inferred_pct": inferred / len(hit) if hit else 0, "uniform": bool(hit) and spread < 0.15,
                "spread": spread, "months_median": statistics.median([s_.months_impaired for _, s_ in hit]) if hit else 0,
                "worst_median": statistics.median(worst) if worst else 1.0}

    # ---------------------------------------------------------------- sites
    from ..terminal.sites import CRITERIA, ORIGIN_LABELS, VERDICT_LABELS, limits
    env.globals.update(site_origin_labels=ORIGIN_LABELS, site_verdict_labels=VERDICT_LABELS)

    def site_filters(request: Request) -> dict:
        q = request.query_params
        fl = {k: q.get(k, "") for k in ("q", "region", "origin", "min_ha", "show")}
        fl["profile"] = q.get("profile", "") if q.get("profile", "") in t.sites.profiles else next(iter(t.sites.profiles))
        return fl

    def run_sites(fl: dict):
        x = t.sites
        return x.screen(x.profiles[fl["profile"]], region=fl["region"], origin=fl["origin"], q=fl["q"],
                        min_ha=_num(fl["min_ha"]), show=fl["show"])

    def _num(v: str) -> float | None:
        try:
            return float(v) if v else None
        except ValueError:
            return None

    @app.get("/terminal/sites", response_class=HTMLResponse)
    def sites(request: Request, page: int = 1):
        x = t.sites
        fl = site_filters(request)
        prof = x.profiles[fl["profile"]]
        found = run_sites(fl)
        page = max(1, page)
        return tpl.TemplateResponse(request, "terminal/sites.html", base_ctx() | {
            "fl": fl, "x": x, "prof": prof, "rows": found[(page - 1) * PAGE: page * PAGE], "total": len(found),
            "page": page, "pages": max(1, (len(found) - 1) // PAGE + 1),
            "qs": urlencode([(k, v) for k, v in fl.items() if v]), "summary": x.summary(prof, fl["region"]),
            "needs": x.needs_room(prof), "site_regions": x.regions(), "limits": limits(prof),
            "origins": sorted({s.origin for s in x.sites})})

    @app.get("/terminal/sites.csv")
    def sites_csv(request: Request):
        fl = site_filters(request)
        buf = io.StringIO()
        w = csv.writer(buf)
        names = list(CRITERIA)
        w.writerow(["id", "name", "region", "province", "comune", "lat", "lon", "origin", "osm", "profile", "verdict",
                    "score", "reason"] + names + ["substation_kv", "sample"])
        def val(r, n: str):
            if n == "cluster":
                return r.cluster
            if n == "flood":
                return r.site.flood
            v = r.site.value(n)
            return "" if v is None else v

        for r in run_sites(fl):
            s = r.site
            w.writerow([s.id, s.name, s.region, s.province, s.comune, s.lat or "", s.lon or "", s.origin, s.osm_url,
                        r.profile.id, r.verdict, r.score, r.headline] + [val(r, n) for n in names]
                       + [s.substation_kv or "", "yes" if s.sample else ""])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="arsenale_sites_{fl["profile"]}.csv"'})

    @app.get("/terminal/sites/{site_id}", response_class=HTMLResponse)
    def site(request: Request, site_id: str, profile: str = ""):
        x = t.sites
        s = x.by_id.get(site_id)
        if not s:
            raise HTTPException(404, "No site with that id.")
        prof = x.profiles.get(profile) or next(iter(x.profiles.values()))
        sc = x.score(s, prof)
        local = x.suppliers(s.region, prof)
        local.sort(key=lambda f: (not f.defence_specialist, -(f.signals.revenue_eur or 0), -f.awards))
        return tpl.TemplateResponse(request, "terminal/site.html", base_ctx() | {
            "s": s, "x": x, "prof": prof, "sc": sc, "fits": x.fits(s), "local": local[:12], "n_local": len(local),
            "needs_here": x.needs_room(prof, s.region), "needs_all": x.needs_room(prof)})

    # ---------------------------------------------------------------- supplier lists
    def lists_page(request: Request, error: str = "", status: int = 200):
        return tpl.TemplateResponse(request, "terminal/lists.html", base_ctx() | {
            "lists": recent_lists(sm), "error": error}, status_code=status)

    @app.get("/terminal/lists", response_class=HTMLResponse)
    def lists(request: Request):
        return lists_page(request)

    @app.post("/terminal/lists")
    async def upload_list(request: Request, file: UploadFile = File(...), name: str = Form("")):
        data = await file.read(MAX_LIST + 1)
        if len(data) > MAX_LIST:
            return lists_page(request, "The file is larger than 5 MB.", 413)
        try:
            lines = match_list(parse_list(data, file.filename or "list.xlsx"), firm_index)
        except BomError as e:
            return lists_page(request, str(e), 422)
        x = save_list(sm, name=name.strip() or (file.filename or "Supplier list"), filename=file.filename or "",
                      rows=lines)
        return RedirectResponse(f"/terminal/lists/{x.id}", status_code=303)

    def list_ctx(list_id: str):
        x = get_list(sm, list_id)
        if not x:
            raise HTTPException(404, "No list with that id.")
        rows = x.rows
        spend: dict[str, float] = defaultdict(float)
        for r in rows:
            if r.get("firm_id"):
                spend[r["firm_id"]] += r.get("spend") or 0
        firms = [t.by_id[i] for i in dict.fromkeys(r["firm_id"] for r in rows if r.get("firm_id")) if i in t.by_id]
        return x, rows, firms, spend

    @app.get("/terminal/lists/{list_id}", response_class=HTMLResponse)
    def show_list(request: Request, list_id: str):
        x, rows, firms, spend = list_ctx(list_id)
        sc = scenario(None, None, None)
        data = rows_for(firms, sc)
        for d in data:
            d["spend"] = spend.get(d["f"].id) or None
        data.sort(key=lambda d: (-(d["spend"] or 0), d["s"].worst_output if d["s"] else 1))
        total_spend = sum(r.get("spend") or 0 for r in rows)
        matched_spend = sum(spend.values())
        unmatched = [r for r in rows if not r.get("firm_id")]
        hit = [d for d in data if d["s"] and d["s"].worst_output < 0.999]
        return tpl.TemplateResponse(request, "terminal/list.html", base_ctx() | {
            "x": x, "rows": data, "n_lines": len(rows), "unmatched": unmatched, "sc": sc,
            "total_spend": total_spend, "matched_spend": matched_spend, "hit": hit,
            "hit_spend": sum(d["spend"] or 0 for d in hit),
            "foreign": [d for d in data if d["f"].control_country and d["f"].control_country not in rules.eligible]})

    @app.get("/terminal/lists/{list_id}/export.csv")
    def export_list(list_id: str):
        x, rows, firms, spend = list_ctx(list_id)
        return csv_response(firms, "arsenale_supplier_list.csv",
                            {"cols": ["spend_eur"], "vals": {f.id: [round(spend.get(f.id) or 0)] for f in firms}})

    @app.post("/terminal/lists/{list_id}/delete")
    def remove_list(list_id: str):
        delete_list(sm, list_id)
        return RedirectResponse("/terminal/lists", status_code=303)
