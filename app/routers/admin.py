"""
Espace ADMINISTRATEUR DE LA PLATEFORME (l'enseignant / l'exploitant).

Supervision de l'agent sans acces au contenu des documents (isolation des
entreprises preservee) : entreprises actives, volumes par statut, derniere
activite, sante des composants, file de traitement, taches periodiques.

    GET  /api/v1/admin/overview
    POST /api/v1/admin/recover        (remettre en file les documents bloques)
    POST /api/v1/admin/scheduler/run  (lancer les taches periodiques pour toutes les entreprises)

Authentification : session ouverte avec un compte platform_admin du noyau,
ou en-tete X-Admin-Token = DOCVAULT_ADMIN_TOKEN.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..envelope import ok
from ..models import Document, Tenant
from ..security import AdminContext, require_platform_admin
from ..services import jobs, scheduler
from .contract import components

router = APIRouter(prefix="/api/v1/admin", tags=["Administration plateforme"])


def overview(db: Session) -> dict:
    tenants = db.execute(select(Tenant).order_by(Tenant.activated_at.desc())).scalars().all()
    status_rows = db.execute(select(Document.tenant_id, Document.status, func.count(), func.coalesce(func.sum(Document.size_bytes), 0))
                             .group_by(Document.tenant_id, Document.status)).all()
    last_activity = dict(db.execute(select(Document.tenant_id, func.max(Document.updated_at)).group_by(Document.tenant_id)).all())
    per_tenant: dict[str, dict] = {}
    for tenant_id, status, count, size in status_rows:
        entry = per_tenant.setdefault(tenant_id, {"documents": 0, "volume_octets": 0, "par_statut": {}})
        entry["documents"] += count
        entry["volume_octets"] += int(size or 0)
        entry["par_statut"][status] = count
    rows = []
    for t in tenants:
        info = per_tenant.get(t.id, {"documents": 0, "volume_octets": 0, "par_statut": {}})
        rows.append({
            "tenant_id": t.id, "etat": t.state, "active_le": t.activated_at,
            "raison_sociale": (t.config or {}).get("raison_sociale") or None,
            "derniere_activite": last_activity.get(t.id), **info,
        })
    totals = {
        "entreprises": len(tenants),
        "documents": sum(r["documents"] for r in rows),
        "volume_octets": sum(r["volume_octets"] for r in rows),
        "en_traitement": sum(r["par_statut"].get("en_traitement", 0) for r in rows),
        "en_erreur": sum(r["par_statut"].get("erreur", 0) for r in rows),
        "a_valider": sum(r["par_statut"].get("a_valider", 0) for r in rows),
    }
    settings = get_settings()
    return {"totaux": totals, "entreprises": rows, "composants": components(),
            "configuration": {"version": settings.agent_version, "stockage": "Nextcloud" if settings.use_nextcloud else "local",
                              "isolation_analyse": settings.parser_isolation, "travailleurs_ocr": settings.workers,
                              "planificateur": settings.scheduler_enabled, "smtp": settings.use_smtp,
                              "antivirus": bool(settings.clamav_host)}}


@router.get("/overview")
def admin_overview(_: AdminContext = Depends(require_platform_admin), db: Session = Depends(get_db)):
    return ok(overview(db))


@router.post("/recover")
def admin_recover(_: AdminContext = Depends(require_platform_admin)):
    return ok({"remis_en_file": jobs.recover()})


@router.post("/scheduler/run")
def admin_scheduler(_: AdminContext = Depends(require_platform_admin)):
    scheduler.run_once()
    return ok({"execute": True})
