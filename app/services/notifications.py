"""
Resume quotidien par e-mail (SMTP, facultatif).

Contenu : documents a valider, contrats arrivant a terme, documents dont la conservation est echue.
Aucune piece jointe ni texte de document : uniquement des references.
Actif si SMTP_HOST est defini ET si l'entreprise a renseigne des adresses.
"""
from __future__ import annotations

import logging
import smtplib
from datetime import date
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import DocStatus, Document, Tenant
from . import lifecycle
from .pipeline import contracts_expiring, tenant_config

log = logging.getLogger("docvault.notifications")


def build_digest(db: Session, tenant: Tenant) -> dict:
    config = tenant_config(tenant)
    to_validate = db.execute(select(Document).where(Document.tenant_id == tenant.id,
                                                    Document.status == DocStatus.A_VALIDER.value)).scalars().all()
    contracts = contracts_expiring(db, tenant.id, config["delai_alerte_contrat_jours"])
    expired = lifecycle.expired_documents(db, tenant.id)
    return {"a_valider": to_validate, "contrats": contracts, "conservation": expired}


def render_digest(company: str, digest: dict) -> str:
    lines = ["Bonjour,", "", f"Voici le resume DocVault du {date.today().strftime('%d/%m/%Y')} pour {company}.", ""]
    sections = [
        ("Documents a valider", digest["a_valider"], lambda d: f"{d.reference} - {d.filename}"),
        ("Contrats arrivant a echeance", digest["contrats"],
         lambda d: f"{d.reference} - {d.counterparty or '?'} - fin le {d.expiry_date.strftime('%d/%m/%Y')}"),
        ("Documents dont la duree de conservation est echue", digest["conservation"],
         lambda d: f"{d.reference} - {d.filename}"),
    ]
    for title, docs, fmt in sections:
        if docs:
            lines.append(f"{title} ({len(docs)}) :")
            lines += [f"  - {fmt(d)}" for d in docs[:20]]
            lines.append("")
    lines += ["Connectez-vous a DocVault pour traiter ces elements.", "", "-- DocVault, agent de gestion documentaire"]
    return "\n".join(lines)


def send_digest(db: Session, tenant: Tenant, force: bool = False) -> bool:
    settings = get_settings()
    config = tenant_config(tenant)
    recipients = [e.strip() for e in config["emails_notification"].split(",") if e.strip()]
    if not settings.use_smtp or not recipients:
        return False
    digest = build_digest(db, tenant)
    if not force and not any(digest.values()):
        return False
    msg = EmailMessage()
    company = config["raison_sociale"] or "votre entreprise"
    msg["Subject"] = f"DocVault - resume du {date.today().strftime('%d/%m/%Y')}"
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(recipients)
    msg.set_content(render_digest(company, digest))
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            if settings.smtp_tls:
                smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        log.warning("Envoi du resume impossible (%s)", exc.__class__.__name__)
        return False
    return True
