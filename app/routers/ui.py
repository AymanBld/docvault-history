"""Navigation, language and signed-in company document browsing."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..envelope import AgentError
from ..i18n import install as install_i18n
from ..i18n import resolve_lang
from ..models import DocStatus, Document
from ..ratelimit import client_ip, limiter
from ..security import (
    ROLE_ADMIN, ROLE_LABELS, ROLE_USER, TenantContext, current_ui_admin, current_ui_tenant, get_active_tenant,
    open_admin_session, open_tenant_session,
)
from ..services.noyau_client import login_with_noyau
from ..services.tenant_config import DEFAULTS

router = APIRouter(prefix="/ui", include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))
install_i18n(templates)



STATUS_LABELS = {
    DocStatus.EN_TRAITEMENT.value: ("En traitement", "info", "clock"),
    DocStatus.A_VALIDER.value: ("À valider", "warning", "edit"),
    DocStatus.ARCHIVE.value: ("Archivé", "success", "check"),
    DocStatus.ERREUR.value: ("Erreur", "danger", "alert"),
}


def _datetime_fr(value: datetime | None) -> str:
    return value.strftime("%d/%m/%Y %H:%M") if value else "-"


def _lang(request: Request) -> str:
    return resolve_lang(request.cookies.get("lang"))


def _nav_counts(ctx: TenantContext | None) -> dict | None:
    if ctx is None:
        return None
    from sqlalchemy import func

    from ..database import SessionLocal

    with SessionLocal() as db:
        to_validate = db.execute(select(func.count()).where(Document.tenant_id == ctx.id,
                                                            Document.status == DocStatus.A_VALIDER.value)).scalar_one()
    return {"a_valider": to_validate}


def _render(request: Request, template: str, ctx: TenantContext | None = None, status_code: int = 200, **data) -> HTMLResponse:
    return templates.TemplateResponse(request, template, {
        "ctx": ctx, "admin": current_ui_admin(request), "lang": _lang(request), "active": data.pop("active", ""),
        "nav_counts": _nav_counts(ctx), **data,
    }, status_code=status_code)


def _guard(request: Request, db: Session) -> TenantContext:
    ctx = current_ui_tenant(request, db)
    if ctx is None:
        if current_ui_admin(request):
            raise AgentError("Espace entreprise", 401)
        raise AgentError("Authentification requise", 401)  # redirige vers /ui/connexion (envelope.py)
    return ctx


@router.get("/connexion", response_class=HTMLResponse)
def login_form(request: Request, db: Session = Depends(get_db)):
    if current_ui_tenant(request, db):
        return RedirectResponse("/ui", status_code=303)
    if current_ui_admin(request):
        return RedirectResponse("/ui/admin", status_code=303)
    return _render(request, "login.html", erreur=None, mode="noyau")


@router.post("/connexion", response_class=HTMLResponse)
def login_submit(request: Request, mode: str = Form("noyau"), email: str = Form(""),
                 password: str = Form(""), admin_token: str = Form(""), db: Session = Depends(get_db)):
    settings = get_settings()
    attempts = limiter("ui_login", settings.login_max_attempts, settings.login_window_seconds)
    ip = client_ip(request)
    wait = attempts.blocked(ip)
    if wait:
        return _render(request, "login.html", status_code=429, mode=mode,
                       erreur=f"Trop de tentatives. Réessayez dans {wait} secondes.")

    erreur = None
    mode = "admin" if mode == "admin" else "noyau"
    if mode == "noyau":
        try:
            account = login_with_noyau(email.strip(), password)
        except ConnectionError:
            account, erreur = None, "Le noyau de la plateforme est injoignable. Réessayez dans un instant."
        if account and account.get("role") == "platform_admin":
            attempts.reset(ip)
            open_admin_session(request, email.strip())
            return RedirectResponse("/ui/admin", status_code=303)
        if account and account.get("company_id"):
            tenant = get_active_tenant(db, account["company_id"])
            if tenant is None:
                erreur = "Votre entreprise n'a pas (ou plus) souscrit à DocVault depuis le catalogue du noyau."
            else:
                attempts.reset(ip)
                role = ROLE_ADMIN if account.get("role") == "company_admin" else ROLE_USER
                open_tenant_session(request, tenant, email.strip(), role)
                return RedirectResponse("/ui", status_code=303)
        elif not erreur:
            erreur = "Email ou mot de passe incorrect."
    else:
        import hmac

        token = settings.admin_token
        if token and admin_token and hmac.compare_digest(token.encode(), admin_token.strip().encode()):
            attempts.reset(ip)
            open_admin_session(request, "Jeton administrateur")
            return RedirectResponse("/ui/admin", status_code=303)
        erreur = "Jeton administrateur invalide." if token else "Aucun jeton administrateur n'est configuré sur ce serveur."

    attempts.hit(ip)
    return _render(request, "login.html", status_code=401, erreur=erreur, mode=mode)


@router.get("/deconnexion")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/ui/connexion", status_code=303)


@router.get("/langue/{code}")
def set_language(code: str, request: Request):
    referer = request.headers.get("referer") or "/ui"
    target = urlparse(referer)
    destination = target.path + (f"?{target.query}" if target.query else "") if target.path.startswith("/") else "/ui"
    if not destination.startswith(("/ui", "/partage")):
        destination = "/ui"
    response = RedirectResponse(destination, status_code=303)
    response.set_cookie("lang", resolve_lang(code), max_age=365 * 24 * 3600, samesite="lax")
    return response


templates.env.filters["datetime_fr"] = _datetime_fr
templates.env.globals.update({"STATUS_LABELS": STATUS_LABELS, "ROLE_LABELS": ROLE_LABELS,
                              "app_version": get_settings().agent_version})


@router.get("", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    _guard(request, db)
    return RedirectResponse("/ui/documents", status_code=303)


@router.get("/documents", response_class=HTMLResponse)
def documents_page(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    query = request.query_params.get("q", "").strip()
    statement = select(Document).where(Document.tenant_id == ctx.id)
    if query:
        pattern = f"%{query}%"
        statement = statement.where(or_(Document.reference.ilike(pattern), Document.filename.ilike(pattern)))
    items = db.scalars(statement.order_by(Document.created_at.desc(), Document.id)).all()
    return _render(request, "documents.html", ctx, active="documents", items=items, query=query)


@router.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    if current_ui_admin(request) is None:
        return RedirectResponse("/ui/connexion", status_code=303)
    return _render(request, "admin.html")


@router.get("/importer", response_class=HTMLResponse)
def upload_page(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    config = {**DEFAULTS, **(ctx.tenant.config or {})}
    return _render(request, "upload.html", ctx, active="upload", config=config)


@router.get("/documents/{document_id}", response_class=HTMLResponse)
def document_page(document_id: str, request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    doc = db.scalar(select(Document).where(Document.tenant_id == ctx.id, Document.id == document_id))
    if doc is None:
        return RedirectResponse("/ui/documents", status_code=303)
    return _render(request, "document.html", ctx, active="documents", doc=doc)
