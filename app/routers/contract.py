"""Expose health and the tenant activation boundary."""
from __future__ import annotations

import time

from fastapi import APIRouter, Body, Depends, Header
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..envelope import AgentError, ok
from ..models import Document, Tenant, TenantState, utcnow
from ..security import get_active_tenant, parse_bearer, set_tenant_key, tenant_key_matches
from ..services.tenant_config import public_schema, validate_config


router = APIRouter(tags=["Contrat d'integration"])
STARTED_AT = time.time()


@router.get("/health")
def health():
    return ok({"uptime_seconds": int(time.time() - STARTED_AT), "version": get_settings().agent_version})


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

    from sqlalchemy import delete

    db.execute(delete(Document).where(Document.tenant_id == tenant.id))
    db.delete(tenant)
    db.commit()
    return ok({"deactivated": True, "data_purged": True})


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


