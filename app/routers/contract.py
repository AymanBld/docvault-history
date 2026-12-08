"""
Routes du contrat d'integration (AGENT_INTEGRATION_CONTRACT, sections 3 et 6).

    GET  /health
    POST /tenant/activate
    POST /tenant/deactivate
    GET  /tenant/{tenant_id}/status
    GET  /config-schema
    POST /exchange/notify          (consomme : facture, commande, expedition)

Toutes les reponses respectent l'enveloppe {status, data, error}.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Body, Depends, Header, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..envelope import AgentError, ok
from ..models import Document, Tenant, TenantState, utcnow
from ..ratelimit import client_ip
from ..security import authenticate_api, get_active_tenant, parse_bearer, set_tenant_key, tenant_key_matches
from ..services import antivirus, jobs
from ..services.bus import CONSUMED_TYPES, ingest_bus_invoice, ingest_bus_reference
from ..services.ocr import ocrmypdf_available, tesseract_available
from ..services.pipeline import purge_tenant
from ..services.storage import get_storage
from ..services.tenant_config import public_schema, validate_config

router = APIRouter(tags=["Contrat d'integration"])
STARTED_AT = time.time()


def components() -> dict:
    tesseract_ok, tesseract_info = tesseract_available()
    storage_ok, storage_info = get_storage().ping()
    av_ok, av_info = antivirus.ping()
    return {
        "ocr": {"ok": tesseract_ok, "detail": tesseract_info},
        # Composant facultatif : "None" = non installe (affiche en neutre, pas en erreur).
        "pdfa": {"ok": True if ocrmypdf_available() else None,
                 "detail": "OCRmyPDF" if ocrmypdf_available() else "non installe (PDF cherchable standard)"},
        "stockage": {"ok": storage_ok, "detail": storage_info},
        "antivirus": {"ok": av_ok, "detail": av_info},
        "file_traitement": {"ok": True, "detail": f"{jobs.queue_size()} document(s) en file"},
    }


@router.get("/health")
def health():
    return ok({"uptime_seconds": int(time.time() - STARTED_AT), "version": get_settings().agent_version,
               "composants": components()})


@router.post("/tenant/activate")
def activate(
    body: dict | None = Body(default=None),
    authorization: str | None = Header(None),
    x_tenant_id: str | None = Header(None, alias="X-Tenant-Id"),
    db: Session = Depends(get_db),
):
    if not x_tenant_id:
        raise AgentError("En-tete X-Tenant-Id manquant", 400)
    api_key = parse_bearer(authorization)
    if not api_key:
        raise AgentError("En-tete Authorization: Bearer <tenant_api_key> manquant", 401)
    if len(x_tenant_id) > 64:
        raise AgentError("X-Tenant-Id invalide", 400)

    raw_config = (body or {}).get("config") or {}
    if not isinstance(raw_config, dict):
        raise AgentError("Le champ 'config' doit etre un objet", 422)

    tenant = db.get(Tenant, x_tenant_id)
    if tenant is None:
        tenant = Tenant(id=x_tenant_id, config=validate_config(raw_config), secrets_enc={})
        db.add(tenant)
    else:
        # Re-souscription : le noyau remet une nouvelle cle, l'ancienne est revoquee.
        tenant.config = validate_config(raw_config, tenant.config)
        tenant.state = TenantState.RUNNING.value
        tenant.activated_at = utcnow()
    set_tenant_key(tenant, api_key)
    db.commit()
    return ok({"activated": True})


@router.post("/tenant/deactivate")
def deactivate(
    authorization: str | None = Header(None),
    x_tenant_id: str | None = Header(None, alias="X-Tenant-Id"),
    db: Session = Depends(get_db),
):
    if not x_tenant_id:
        raise AgentError("En-tete X-Tenant-Id manquant", 400)
    tenant = db.get(Tenant, x_tenant_id)
    if tenant is None:
        return ok({"deactivated": True, "data_purged": True})  # idempotent
    if not tenant_key_matches(tenant, parse_bearer(authorization)):
        raise AgentError("Cle API invalide pour ce tenant", 403)

    report = purge_tenant(db, tenant)
    return ok({"deactivated": True, "data_purged": report["stockage_purge"], **report})


@router.get("/tenant/{tenant_id}/status")
def tenant_status(tenant_id: str, authorization: str | None = Header(None), db: Session = Depends(get_db)):
    tenant = get_active_tenant(db, tenant_id)
    if tenant is None:
        return ok({"state": "inactive"})
    data: dict = {"state": TenantState.RUNNING.value, "activated_at": tenant.activated_at}
    # Les statistiques ne sont revelees qu'au detenteur de la cle du tenant.
    if tenant_key_matches(tenant, parse_bearer(authorization)):
        rows = db.execute(
            select(Document.status, func.count()).where(Document.tenant_id == tenant.id).group_by(Document.status)
        ).all()
        data["documents"] = {status: count for status, count in rows}
    return ok(data)


@router.get("/config-schema")
def config_schema():
    return ok(public_schema())


@router.post("/exchange/notify")
def exchange_notify(
    request: Request,
    body: dict = Body(...),
    authorization: str | None = Header(None),
    x_tenant_id: str | None = Header(None, alias="X-Tenant-Id"),
    db: Session = Depends(get_db),
):
    tenant = authenticate_api(db, x_tenant_id, authorization, client_ip(request))
    object_type = body.get("object_type")
    if object_type not in CONSUMED_TYPES:
        # Type non consomme : ignore sans erreur (robustesse face aux evolutions du registre).
        return ok({"processed": False, "raison": f"type '{object_type}' non consomme par DocVault"})

    try:
        version = int(body.get("version") or 1)
    except (TypeError, ValueError):
        version = 1
    external_id = str(body.get("external_id") or "")
    payload = body.get("payload") or {}
    if object_type == "facture":
        doc, action = ingest_bus_invoice(db, tenant, external_id, version, payload)
        return ok({"processed": True, "action": action, "document_id": doc.id, "reference": doc.reference})
    obj, action = ingest_bus_reference(db, tenant, object_type, external_id, version, payload)
    return ok({"processed": True, "action": action, "object_type": object_type, "external_id": obj.external_id})
