"""
Authentification, roles et isolation multi-tenant.

Identites possibles (le contrat interdit a l'agent de "deviner" l'entreprise) :

1. API (noyau, scripts) : `Authorization: Bearer <tenant_api_key>` + `X-Tenant-Id`.
   La cle est comparee a son empreinte SHA-256 (jamais stockee en clair).
   Role : administrateur de l'entreprise (detenteur de la cle).

2. Interface web, espace ENTREPRISE : session signee (cookie HttpOnly,
   SameSite=Lax) ouverte avec un compte du noyau :
     - company_admin  -> role "admin"
     - company_user   -> role "utilisateur" (consultation, depot, correction,
                         validation ; pas de suppression, destruction,
                         parametres ni approbation).
   Les ecritures exigent l'en-tete X-Requested-With: DocVault (anti-CSRF).

3. Espace ADMINISTRATEUR DE LA PLATEFORME (l'enseignant) : compte
   platform_admin du noyau, ou jeton DOCVAULT_ADMIN_TOKEN. Il supervise
   l'agent (entreprises actives, volumes, sante, file de traitement) SANS
   acces au contenu des documents : l'isolation des donnees est preservee.
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from .config import get_settings
from .crypto import decrypt, hash_secret, same_hash
from .database import get_db
from .envelope import AgentError
from .models import Tenant, TenantState
from .ratelimit import client_ip, limiter

CSRF_HEADER_VALUE = "DocVault"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

ROLE_ADMIN = "admin"
ROLE_USER = "utilisateur"
ROLE_LABELS = {ROLE_ADMIN: "Administrateur", ROLE_USER: "Utilisateur"}

# Actions reservees a l'administrateur de l'entreprise.
ADMIN_ONLY = {"delete", "destroy", "settings", "legal_hold", "approve", "revoke_share"}


@dataclass
class TenantContext:
    tenant: Tenant
    actor: str          # "api" | "utilisateur"
    user_label: str     # libelle affiche dans le journal (jamais la cle)
    role: str = ROLE_ADMIN

    @property
    def id(self) -> str:
        return self.tenant.id

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    def can(self, action: str) -> bool:
        return self.is_admin or action not in ADMIN_ONLY

    def require(self, action: str) -> None:
        if not self.can(action):
            raise AgentError("Action reservee a l'administrateur de l'entreprise", 403)


@dataclass
class AdminContext:
    label: str


def parse_bearer(authorization: str | None) -> str | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization[len("Bearer "):].strip()
    return token or None


def tenant_key_matches(tenant: Tenant, provided: str | None) -> bool:
    return same_hash(tenant.api_key_hash, provided)


def tenant_api_key(tenant: Tenant) -> str:
    """Cle en clair, uniquement pour signer les appels sortants vers le noyau."""
    return decrypt(tenant.api_key_enc) or ""


def set_tenant_key(tenant: Tenant, api_key: str) -> None:
    from .crypto import encrypt

    tenant.api_key = None
    tenant.api_key_hash = hash_secret(api_key)
    tenant.api_key_enc = encrypt(api_key)


def key_fingerprint(tenant: Tenant) -> str:
    """Empreinte courte stockee en session : une re-activation invalide les sessions ouvertes."""
    return (tenant.api_key_hash or "")[:16]


def get_active_tenant(db: Session, tenant_id: str | None) -> Tenant | None:
    if not tenant_id:
        return None
    tenant = db.get(Tenant, tenant_id)
    if tenant is None or tenant.state != TenantState.RUNNING.value:
        return None
    return tenant



_api_failures = None


def _failure_limiter():
    global _api_failures
    if _api_failures is None:
        _api_failures = limiter("api_auth_failures", 30, 60)
    return _api_failures


def authenticate_api(db: Session, tenant_id: str | None, authorization: str | None, ip: str = "") -> Tenant:
    if not tenant_id:
        raise AgentError("En-tete X-Tenant-Id manquant", 400)
    token = parse_bearer(authorization)
    if not token:
        raise AgentError("En-tete Authorization: Bearer <tenant_api_key> manquant", 401)
    failures = _failure_limiter()
    failures.check(ip or "?")
    tenant = get_active_tenant(db, tenant_id)
    if tenant is None or not tenant_key_matches(tenant, token):
        failures.hit(ip or "?")
        # Message identique dans les deux cas : on ne revele pas l'existence d'un tenant.
        raise AgentError("Tenant inconnu, inactif ou cle API invalide", 403)
    return tenant


# ---------------------------------------------------------------------------
# Sessions de l'interface
# ---------------------------------------------------------------------------

def open_tenant_session(request: Request, tenant: Tenant, user_label: str, role: str) -> None:
    request.session.clear()
    request.session.update({
        "kind": "tenant", "tenant_id": tenant.id, "key_fp": key_fingerprint(tenant),
        "user_label": user_label[:80], "role": role if role in ROLE_LABELS else ROLE_USER,
    })


def open_admin_session(request: Request, label: str) -> None:
    request.session.clear()
    request.session.update({"kind": "platform_admin", "user_label": label[:80]})


def current_ui_tenant(request: Request, db: Session) -> TenantContext | None:
    session = request.session
    if session.get("kind") != "tenant":
        return None
    tenant = get_active_tenant(db, session.get("tenant_id"))
    if tenant is None or session.get("key_fp") != key_fingerprint(tenant):
        return None
    return TenantContext(tenant=tenant, actor="utilisateur", user_label=session.get("user_label", ""),
                         role=session.get("role", ROLE_USER))


def current_ui_admin(request: Request) -> AdminContext | None:
    if request.session.get("kind") == "platform_admin":
        return AdminContext(label=request.session.get("user_label", "Administrateur"))
    return None


def require_tenant(
    request: Request,
    authorization: str | None = Header(None),
    x_tenant_id: str | None = Header(None, alias="X-Tenant-Id"),
    db: Session = Depends(get_db),
) -> TenantContext:
    """Dependance FastAPI : resout le tenant appelant (API ou session web)."""
    if authorization or x_tenant_id:
        tenant = authenticate_api(db, x_tenant_id, authorization, client_ip(request))
        return TenantContext(tenant=tenant, actor="api", user_label="API", role=ROLE_ADMIN)

    ctx = current_ui_tenant(request, db)
    if ctx is None:
        if request.session.get("kind") == "tenant":
            request.session.clear()
        raise AgentError("Authentification requise", 401)
    if request.method not in SAFE_METHODS and request.headers.get("X-Requested-With") != CSRF_HEADER_VALUE:
        raise AgentError("Requete refusee (protection CSRF)", 403)
    return ctx


def require_platform_admin(
    request: Request,
    x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
) -> AdminContext:
    token = get_settings().admin_token
    if x_admin_token is not None:
        if token and hmac.compare_digest(token.encode(), x_admin_token.encode()):
            return AdminContext(label="Jeton administrateur")
        raise AgentError("Jeton administrateur invalide", 403)
    ctx = current_ui_admin(request)
    if ctx is None:
        raise AgentError("Authentification administrateur requise", 401)
    if request.method not in SAFE_METHODS and request.headers.get("X-Requested-With") != CSRF_HEADER_VALUE:
        raise AgentError("Requete refusee (protection CSRF)", 403)
    return ctx
