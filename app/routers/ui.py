"""
Interface web de l'agent DocVault (/ui).

Deux espaces :
  * ENTREPRISE   : tableau de bord, import, documents, parametres ;
  * ADMINISTRATEUR DE LA PLATEFORME (/ui/admin) : supervision de l'agent,
                   sans acces au contenu des documents.

Rendu cote serveur (Jinja2) + JavaScript sans framework. Aucune ressource
externe (CDN) : l'agent n'effectue aucun appel reseau non declare.
Langues : francais, arabe (RTL), anglais. Theme clair / sombre.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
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
from ..services import analytics, lifecycle, pipeline, sharing
from ..services.amounts import amount_to_words_dzd, format_dzd
from ..services.bus import matching_for
from ..services.charts import column_chart
from ..services.classifier import CATEGORIES, category_label
from ..services.lifecycle import WORKFLOW_LABELS
from ..services.noyau_client import login_with_noyau
from ..services.search import search_documents, snippet, statistics
from ..services.storage import get_storage
from ..services.tenant_config import CONFIG_SCHEMA, UI_GROUPS
from .admin import overview
from .contract import components
from .documents import build_query

router = APIRouter(prefix="/ui", include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))
install_i18n(templates)

STATUS_LABELS = {
    DocStatus.EN_TRAITEMENT.value: ("En traitement", "info", "clock"),
    DocStatus.A_VALIDER.value: ("À valider", "warning", "edit"),
    DocStatus.ARCHIVE.value: ("Archivé", "success", "check"),
    DocStatus.ERREUR.value: ("Erreur", "danger", "alert"),
}
SOURCE_LABELS = {"upload": "Import", "bus": "Bus du noyau", "email": "E-mail", "dossier": "Dossier surveillé",
                 "version": "Nouvelle version", "scission": "Découpage"}
FIELD_LABELS = {
    "titre": "Titre", "numero": "Numéro", "intitule": "Intitulé", "date_document": "Date du document",
    "emetteur": "Émetteur / vendeur", "fournisseur": "Fournisseur", "client": "Client / acheteur",
    "adresse_emetteur": "Adresse de l'émetteur", "adresse_client": "Adresse du client",
    "forme_juridique": "Forme juridique", "capital_social": "Capital social", "nif_emetteur": "NIF émetteur",
    "nif_client": "NIF client", "nis_emetteur": "NIS émetteur", "nis_client": "NIS client", "rc_emetteur": "RC émetteur",
    "rc_client": "RC client", "article_imposition": "Article d'imposition", "rib": "RIB", "email": "E-mail",
    "telephone": "Téléphone", "montant_ht": "Total HT", "remise": "Remise", "taux_tva": "Taux TVA (%)",
    "montant_tva": "Montant TVA", "droit_timbre": "Droit de timbre", "montant_ttc": "Total TTC",
    "net_a_payer": "Net à payer", "montant_en_lettres": "Montant en lettres", "mode_paiement": "Mode de paiement",
    "conditions_paiement": "Conditions de paiement", "date_echeance": "Date d'échéance",
    "date_livraison": "Date de livraison", "validite_offre": "Validité de l'offre",
    "reference_commande": "Référence commande", "statut_paiement": "Statut du paiement",
    "nombre_articles": "Nombre d'articles", "quantite_totale": "Quantité totale", "total_lignes_ht": "Total des lignes HT",
    "article_principal": "Article principal", "prix_unitaire_max": "Prix unitaire le plus élevé",
    "partie_1": "Partie 1", "partie_2": "Partie 2", "objet": "Objet", "type_duree": "Type de durée",
    "date_debut": "Date de début", "date_fin": "Date de fin", "duree": "Durée", "preavis": "Préavis",
    "poste": "Poste / fonction", "lieu_travail": "Lieu de travail", "lieu_signature": "Lieu de signature",
    "nombre_exemplaires": "Nombre d'exemplaires", "modalite_paiement": "Modalité de paiement", "salaire": "Salaire",
    "loyer": "Loyer", "montant": "Montant", "periode_essai": "Période d'essai", "juridiction": "Juridiction",
    "tacite_reconduction": "Tacite reconduction", "salaire_base": "Salaire de base", "salaire_brut": "Salaire brut",
    "primes": "Primes", "cotisations": "Cotisations", "net_a_payer_paie": "Net à payer", "irg": "IRG",
    "retenue_securite_sociale": "Retenue sécurité sociale", "periode": "Période", "matricule": "Matricule",
    "salarie": "Salarié", "date_embauche": "Date d'embauche", "jours_travailles": "Jours travaillés",
    "numero_securite_sociale": "N° de sécurité sociale", "solde_initial": "Solde initial", "solde_final": "Solde final",
    "banque": "Banque", "numero_compte": "N° de compte", "titulaire": "Titulaire", "periode_releve": "Période du relevé",
    "total_debit": "Total débit", "total_credit": "Total crédit", "organisme": "Organisme", "beneficiaire": "Bénéficiaire",
    "lieu": "Lieu", "signataire": "Signataire", "numero_immatriculation": "N° d'immatriculation",
    "langue": "Langue", "mots_cles": "Mots-clés", "wilaya": "Wilaya", "devise": "Devise",
    "references_legales": "Références légales", "source": "Source",
}
FIELD_GROUPS = [
    ("Identification", ["titre", "numero", "intitule", "date_document", "periode", "langue", "devise", "wilaya", "mots_cles",
                        "references_legales", "source"]),
    ("Parties", ["emetteur", "fournisseur", "adresse_emetteur", "client", "adresse_client", "partie_1", "partie_2",
                 "salarie", "organisme", "beneficiaire", "banque", "titulaire", "signataire", "lieu", "lieu_signature"]),
    ("Montants", ["montant_ht", "remise", "taux_tva", "montant_tva", "droit_timbre", "montant_ttc", "net_a_payer",
                  "montant_en_lettres", "montant", "loyer", "salaire", "salaire_base", "salaire_brut", "primes",
                  "cotisations", "irg", "retenue_securite_sociale", "solde_initial", "solde_final", "total_debit",
                  "total_credit", "capital_social", "total_lignes_ht", "nombre_articles", "quantite_totale",
                  "article_principal", "prix_unitaire_max"]),
    ("Conditions et durée", ["mode_paiement", "conditions_paiement", "statut_paiement", "date_echeance", "date_livraison",
                               "validite_offre", "reference_commande", "date_debut", "date_fin", "duree", "type_duree",
                               "preavis", "periode_essai", "tacite_reconduction", "modalite_paiement", "objet", "poste",
                               "lieu_travail", "juridiction", "nombre_exemplaires", "periode_releve", "date_embauche",
                               "jours_travailles"]),
    ("Identifiants légaux", ["forme_juridique", "nif_emetteur", "nis_emetteur", "rc_emetteur", "article_imposition",
                             "nif_client", "nis_client", "rc_client", "rib", "numero_compte", "matricule",
                             "numero_securite_sociale", "numero_immatriculation", "telephone", "email"]),
]
HIDDEN_FIELDS = {"presence_prix_unitaire", "presence_designation", "presence_cachet", "mention_signature",
                 "date_fin_calculee", "lignes"}
MONEY_FIELDS = {"montant_ht", "remise", "montant_tva", "droit_timbre", "montant_ttc", "net_a_payer", "montant", "loyer",
                "salaire", "salaire_base", "salaire_brut", "primes", "cotisations", "irg", "retenue_securite_sociale",
                "solde_initial", "solde_final", "total_debit", "total_credit", "capital_social", "total_lignes_ht",
                "prix_unitaire_max"}


def _date_fr(value) -> str:
    if not value:
        return "-"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d/%m/%Y")


def _datetime_fr(value: datetime | None) -> str:
    return value.strftime("%d/%m/%Y %H:%M") if value else "-"


def _filesize(n: int | None) -> str:
    n = float(n or 0)
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit == "o" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} o"


def _input_value(value) -> str:
    """Valeur editable : montants au format francais (200 000,00), taux sans decimale inutile."""
    if isinstance(value, bool) or value is None:
        return "" if value is None else str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 100:
            return str(int(value))
        entier, dec = f"{value:,.2f}".split(".")
        return f"{entier.replace(',', ' ')},{dec}"
    return str(value)


def _grouped_fields(fields: dict) -> list[tuple[str, list[tuple[str, object]]]]:
    visible = {k: v for k, v in (fields or {}).items() if k not in HIDDEN_FIELDS and not k.startswith("presence")}
    out, used = [], set()
    for title, keys in FIELD_GROUPS:
        items = [(k, visible[k]) for k in keys if k in visible]
        used.update(k for k, _ in items)
        if items:
            out.append((title, items))
    rest = [(k, v) for k, v in visible.items() if k not in used]
    if rest:
        out.append(("Autres informations", rest))
    return out


def _compact(value) -> str:
    value = float(value or 0)
    for limit, suffix in ((1e9, " Md"), (1e6, " M"), (1e3, " k")):
        if abs(value) >= limit:
            return f"{value / limit:.1f}".rstrip("0").rstrip(".").replace(".", ",") + suffix
    return f"{value:.0f}"


templates.env.filters.update({
    # Montants et pourcentages isoles (<bdi dir="ltr">) : ordre correct en arabe (droite a gauche).
    "dzd": lambda v: Markup('<bdi dir="ltr">%s</bdi>') % format_dzd(float(v)) if v not in (None, "") else "-",
    "date_fr": _date_fr, "datetime_fr": _datetime_fr, "categorie": category_label,
    "filesize": lambda n: Markup('<bdi dir="ltr">%s</bdi>') % _filesize(n),
    "pct": lambda v: Markup('<bdi dir="ltr">%s</bdi>') % f"{round(float(v) * 100)} %" if v is not None else "-",
    "en_lettres": lambda v: amount_to_words_dzd(float(v)) if v not in (None, "") else "",
    "input_value": _input_value, "compact": _compact,
    "snippet": lambda text, terms: Markup(snippet(text, terms) or ""),
})
templates.env.globals.update({
    "CATEGORIES": CATEGORIES, "STATUS_LABELS": STATUS_LABELS, "FIELD_LABELS": FIELD_LABELS,
    "WORKFLOW_LABELS": WORKFLOW_LABELS, "SOURCE_LABELS": SOURCE_LABELS,
    "MONEY_FIELDS": MONEY_FIELDS, "ROLE_LABELS": ROLE_LABELS, "today": date.today, "grouped_fields": _grouped_fields,
    "app_version": get_settings().agent_version, "column_chart": column_chart,
})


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


# ---------------------------------------------------------------------------
# Connexion, langue
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Espace entreprise
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    config = pipeline.tenant_config(ctx.tenant)
    stats = statistics(db, ctx.id)
    q = build_query({"par_page": "8"})
    recent = search_documents(db, ctx.id, q)["items"]
    to_validate = search_documents(db, ctx.id, build_query({"statut": "a_valider", "par_page": "6"}))
    onboarding = [
        ("Compléter le profil de l'entreprise", bool(config["raison_sociale"] or config["nif_entreprise"]), "/ui/parametres"),
        ("Importer un premier document", stats["total"] > 0, "/ui/importer"),
        ("Valider un document proposé", stats["par_statut"]["archive"] > 0, "/ui/documents?statut=a_valider"),
    ]
    return _render(request, "dashboard.html", ctx, active="dashboard", stats=stats, recent=recent,
                   to_validate=to_validate, config=config, onboarding=onboarding,
                   expiring=pipeline.contracts_expiring(db, ctx.id, config["delai_alerte_contrat_jours"])[:6],
                   series=analytics.monthly_series(db, ctx.id, 6), components=components())


@router.get("/importer", response_class=HTMLResponse)
def upload_page(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    return _render(request, "upload.html", ctx, active="upload", config=pipeline.tenant_config(ctx.tenant))


@router.get("/documents", response_class=HTMLResponse)
def documents_page(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    params = {k: v for k, v in request.query_params.items() if v}
    started = datetime.now()
    query = build_query(params)
    result = search_documents(db, ctx.id, query)
    elapsed_ms = (datetime.now() - started).total_seconds() * 1000
    base_params = {k: v for k, v in params.items() if k != "page"}
    advanced = any(params.get(k) for k in ("source", "date_min", "date_max", "montant_min", "montant_max", "tiers", "nif",
                                           "numero", "sens", "etiquette", "circuit", "doublons", "versions"))
    return _render(request, "documents.html", ctx, active="documents", result=result, params=params,
                   base_params=base_params, elapsed_ms=elapsed_ms, advanced=advanced)


@router.get("/documents/{document_id}", response_class=HTMLResponse)
def document_page(document_id: str, request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    try:
        doc = pipeline.get_document(db, ctx.id, document_id)
    except AgentError:
        return RedirectResponse("/ui/documents", status_code=303)

    def _safe(doc_id):
        try:
            return pipeline.get_document(db, ctx.id, doc_id) if doc_id else None
        except AgentError:
            return None

    root = doc.parent_id or doc.id
    versions = db.execute(select(Document).where(Document.tenant_id == ctx.id,
                                                 or_(Document.id == root, Document.parent_id == root))
                          .order_by(Document.version)).scalars().all()
    location = get_storage().public_location(doc.storage_path) if doc.storage_path else None
    return _render(request, "document.html", ctx, active="documents", doc=doc, related=_safe(doc.related_document_id),
                   duplicate=_safe(doc.duplicate_of), versions=versions if len(versions) > 1 else [],
                   comments=lifecycle.list_comments(db, ctx.id, doc.id),
                   shares=sharing.list_links(db, ctx.id, doc.id), share_status=sharing.link_status,
                   matching=matching_for(db, doc), location=location,
                   config=pipeline.tenant_config(ctx.tenant))



@router.get("/parametres", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    ctx = _guard(request, db)
    return _render(request, "settings.html", ctx, active="settings", config=pipeline.tenant_config(ctx.tenant),
                   schema=CONFIG_SCHEMA, groups=UI_GROUPS)



# ---------------------------------------------------------------------------
# Espace administrateur de la plateforme
# ---------------------------------------------------------------------------

@router.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request, db: Session = Depends(get_db)):
    if current_ui_admin(request) is None:
        return RedirectResponse("/ui/connexion", status_code=303)
    return _render(request, "admin.html", None, active="admin", data=overview(db))
