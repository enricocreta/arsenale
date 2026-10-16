"""Content Check web app."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import __version__
from ..content_check import BomError, build_plan, parse_bom, run_audit
from ..content_check.engine import ORIGIN_LABELS
from ..content_check.report import build_report
from ..content_check.samples import sample_bom, template_bom
from ..db import delete_audit, get_audit, make_sessionmaker, recent_audits, save_audit
from ..registry import SAMPLE_SUPPLIERS, Registry, load_registry
from ..rules import Rules, load_rules
from ..terminal.data import Terminal
from .terminal import register as register_terminal

HERE = Path(__file__).parent
MAX_UPLOAD = 5 * 1024 * 1024
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _auth_dependency():
    """HTTP Basic auth when ARSENALE_PASSWORD is set. Off otherwise (local use)."""
    password = os.environ.get("ARSENALE_PASSWORD")
    if not password:
        return lambda: None
    user = os.environ.get("ARSENALE_USER", "arsenale")
    basic = HTTPBasic()

    def check(creds: HTTPBasicCredentials = Depends(basic)):
        ok = secrets.compare_digest(creds.username, user) and secrets.compare_digest(creds.password, password)
        if not ok:
            raise HTTPException(401, "Wrong username or password.", headers={"WWW-Authenticate": "Basic"})
    return check


def create_app(db_url: str | None = None, registry: Registry | None = None, rules: Rules | None = None,
               terminal: Terminal | None = None) -> FastAPI:
    sm = make_sessionmaker(db_url)
    registry = registry or load_registry()
    # the sample BOM names fictional firms, so it always runs against the fictional registry
    sample_reg = registry if "SAMPLE" in registry.source.upper() else load_registry(SAMPLE_SUPPLIERS)
    rules = rules or load_rules()
    app = FastAPI(title="Arsenale Content Check", version=__version__, dependencies=[Depends(_auth_dependency())])
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    tpl = Jinja2Templates(directory=HERE / "templates")
    tpl.env.globals.update(origin_labels=ORIGIN_LABELS, version=__version__,
                           sample_registry="SAMPLE" in registry.source.upper(),
                           registry_size=len(registry.suppliers), registry_name=registry.source)
    tpl.env.filters["eur"] = lambda v: f"€{v:,.0f}" if v is not None else "–"
    tpl.env.filters["pct"] = lambda v: f"{v * 100:.1f}%" if v is not None else "–"
    register_terminal(app, tpl, terminal or Terminal(), rules, registry, sm)

    def run(data: bytes, filename: str, product: str, agreements: list[str], margin_pts: float, reg=None):
        reg = reg or registry
        bom = parse_bom(data, filename)
        audit = run_audit(bom, reg, rules, product=product, agreements_on=frozenset(agreements))
        margin = max(0.0, min(margin_pts, 20.0)) / 100
        plan = build_plan(audit, reg, rules, margin=margin)
        return save_audit(sm, product=audit.product, filename=filename, result=audit.to_dict(),
                          plan=plan.to_dict(), margin=margin)

    def index_page(request: Request, error: str = "", status: int = 200):
        return tpl.TemplateResponse(request, "index.html", {
            "audits": recent_audits(sm), "agreements": rules.agreement, "rules": rules, "error": error,
        }, status_code=status)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return index_page(request)

    @app.post("/audits")
    async def create(request: Request, file: UploadFile = File(...), product: str = Form(""),
                     agreements: list[str] = Form(default=[]), margin: float = Form(3.0)):
        data = await file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            return index_page(request, "The file is larger than 5 MB. Split it or remove images and macros.", 413)
        try:
            a = run(data, file.filename or "upload.xlsx", product.strip(), agreements, margin)
        except BomError as e:
            return index_page(request, str(e), 422)
        return RedirectResponse(f"/audits/{a.id}", status_code=303)

    @app.post("/audits/sample")
    def create_sample(margin: float = Form(3.0)):
        a = run(sample_bom(), "sample_bom_FICTIONAL.xlsx", "UAV ground control station (sample)", [], margin,
                sample_reg)
        return RedirectResponse(f"/audits/{a.id}", status_code=303)

    @app.get("/audits/{audit_id}.json")
    def as_json(audit_id: str):
        a = get_audit(sm, audit_id)
        if not a:
            raise HTTPException(404, "No audit with that id.")
        return JSONResponse({"id": a.id, "result": a.result, "plan": a.plan})

    @app.get("/audits/{audit_id}", response_class=HTMLResponse)
    def show(request: Request, audit_id: str):
        a = get_audit(sm, audit_id)
        if not a:
            raise HTTPException(404, "No audit with that id.")
        result, plan = a.result, a.plan
        rows = {l["row"]: l for l in result["lines"]}
        client = {
            "threshold": result["threshold"], "target": plan["target"], "totals": result["totals"],
            "candidates": plan["candidates"], "planRows": [s["row"] for s in plan["steps"]],
            "confirmations": [{"row": r, "value": rows[r]["value"], "label": rows[r]["label"],
                               "country": rows[r]["country"], "origin_class": rows[r]["origin_class"]}
                              for r in plan["confirmations"]],
        }
        return tpl.TemplateResponse(request, "audit.html", {
            "a": a, "r": result, "p": plan, "rows": rows, "client_json": json.dumps(client).replace("</", "<\\/"),
        })

    @app.get("/audits/{audit_id}/report.xlsx")
    def report(audit_id: str):
        a = get_audit(sm, audit_id)
        if not a:
            raise HTTPException(404, "No audit with that id.")
        safe = "".join(ch if ch.isalnum() else "_" for ch in a.product)[:60] or "audit"
        return Response(build_report(a.result, a.plan, a.id), media_type=XLSX,
                        headers={"Content-Disposition": f'attachment; filename="ContentCheck_{safe}.xlsx"'})

    @app.post("/audits/{audit_id}/delete")
    def remove(audit_id: str):
        delete_audit(sm, audit_id)
        return RedirectResponse("/", status_code=303)

    @app.get("/template.xlsx")
    def template():
        return Response(template_bom(), media_type=XLSX,
                        headers={"Content-Disposition": 'attachment; filename="Arsenale_BOM_template.xlsx"'})

    @app.get("/sample.xlsx")
    def sample():
        return Response(sample_bom(), media_type=XLSX,
                        headers={"Content-Disposition": 'attachment; filename="Arsenale_sample_BOM_FICTIONAL.xlsx"'})

    @app.get("/healthz")
    def health():
        return {"ok": True, "version": __version__, "rules": f"{rules.name} {rules.version}",
                "registry": registry.source, "suppliers": len(registry.suppliers)}

    return app

