"""
API de gestion (JSON sauf export), authentifiee par tenant.

    GET  /api/v1/me | /api/v1/stats | /api/v1/analytics
    GET  /api/v1/settings  PUT /api/v1/settings          (admin ; profil et numerisation/classement)
    GET  /api/v1/retention                                (conservation echue)
    GET  /api/v1/exports/documents.csv
    POST /api/v1/maintenance/enrich                       (completer les metadonnees des anciens documents)
    POST /api/v1/tasks/run                                (lancer les taches periodiques maintenant)
"""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..envelope import ok
from ..security import ROLE_LABELS, TenantContext, require_tenant
from ..services import analytics, exports, lifecycle, scheduler
from ..services.pipeline import tenant_config
from ..services.search import document_summary, search_documents, statistics
from ..services.tenant_config import CONFIG_SCHEMA, UI_GROUPS, UI_KEYS, validate_config
from .documents import build_query

router = APIRouter(prefix="/api/v1", tags=["Gestion"])


def _file(content: bytes, filename: str, media_type: str) -> Response:
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "private, no-store"})


@router.get("/me")
def me(ctx: TenantContext = Depends(require_tenant)):
    return ok({"tenant_id": ctx.id, "utilisateur": ctx.user_label, "role": ctx.role,
               "role_libelle": ROLE_LABELS.get(ctx.role, ctx.role),
               "permissions": {a: ctx.can(a) for a in ("delete", "destroy", "settings", "legal_hold", "approve")}})


@router.get("/stats")
def stats(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(statistics(db, ctx.id))


@router.get("/analytics")
def analytics_route(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(analytics.overview(db, ctx.id))


@router.get("/settings")
def get_settings_route(ctx: TenantContext = Depends(require_tenant)):
    values = tenant_config(ctx.tenant)
    return ok({"valeurs": {k: v for k, v in values.items() if k in UI_KEYS},
               "schema": {**CONFIG_SCHEMA, "properties": {k: v for k, v in CONFIG_SCHEMA["properties"].items() if k in UI_KEYS}},
               "groupes": UI_GROUPS})


@router.put("/settings")
def put_settings(body: dict = Body(...), ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    ctx.require("settings")
    # Seuls le profil et les reglages de numerisation / classement se modifient ici.
    ctx.tenant.config = validate_config({k: v for k, v in body.items() if k in UI_KEYS}, ctx.tenant.config)
    db.commit()
    return ok({"valeurs": {k: v for k, v in ctx.tenant.config.items() if k in UI_KEYS}})


@router.get("/retention")
def retention(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok([document_summary(d) for d in lifecycle.expired_documents(db, ctx.id)])



@router.get("/exports/documents.csv")
def export_documents(request: Request, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    params = {**dict(request.query_params), "par_page": "200"}
    query = build_query(params)
    rows = []
    for page in range(1, 51):
        query.page = page
        result = search_documents(db, ctx.id, query)
        rows += result["items"]
        if page >= result["pages"]:
            break
    return _file(exports.documents_csv(rows), "documents.csv", "text/csv; charset=utf-8")



@router.post("/maintenance/enrich")
def enrich(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    """Ajoute les metadonnees manquantes aux documents existants (sans modifier les valeurs ni les fichiers)."""
    from sqlalchemy import select

    from ..models import Document
    from ..services.pipeline import enrich_existing

    ctx.require("settings")
    docs = db.execute(select(Document).where(Document.tenant_id == ctx.id)).scalars().all()
    total = {"documents": 0, "champs": 0}
    for doc in docs:
        added = enrich_existing(db, doc)
        if added:
            total["documents"] += 1
            total["champs"] += added
    db.commit()
    return ok(total)


@router.post("/tasks/run")
def run_tasks(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    ctx.require("settings")
    return ok(scheduler.run_tenant(db, ctx.tenant))
