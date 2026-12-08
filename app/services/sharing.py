"""
Liens de partage securises (telechargement par un tiers : expert-comptable, banque...).

* jeton aleatoire de 256 bits, stocke uniquement sous forme d'empreinte ;
* expiration obligatoire (plafonnee par le parametre de l'entreprise) ;
* mot de passe facultatif (PBKDF2), nombre maximal de telechargements ;
* revocation a tout moment ; chaque telechargement est journalise ;
* l'integrite du fichier est verifiee avant chaque envoi.
"""
from __future__ import annotations

import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..crypto import hash_password, hash_secret, verify_password
from ..envelope import AgentError
from ..models import Document, ShareLink, utcnow
from ..security import TenantContext


def create_link(db: Session, ctx: TenantContext, doc: Document, days: int, password: str | None,
                max_downloads: int | None, max_days: int) -> tuple[ShareLink, str]:
    if not doc.is_archived:
        raise AgentError("Seuls les documents archives peuvent etre partages", 409)
    days = max(1, min(int(days or 7), max_days))
    token = secrets.token_urlsafe(32)
    link = ShareLink(
        tenant_id=ctx.id, document_id=doc.id, token_hash=hash_secret(token),
        password_hash=hash_password(password) if password else None,
        expires_at=utcnow() + timedelta(days=days),
        max_downloads=max_downloads if max_downloads and max_downloads > 0 else None,
        created_by=(ctx.user_label or ctx.actor)[:80],
    )
    db.add(link)
    db.commit()
    return link, token


def list_links(db: Session, tenant_id: str, document_id: str) -> list[ShareLink]:
    return list(db.execute(select(ShareLink).where(ShareLink.tenant_id == tenant_id, ShareLink.document_id == document_id)
                           .order_by(ShareLink.created_at.desc())).scalars())


def revoke(db: Session, ctx: TenantContext, link_id: str) -> None:
    link = db.execute(select(ShareLink).where(ShareLink.id == link_id, ShareLink.tenant_id == ctx.id)).scalar_one_or_none()
    if link is None:
        raise AgentError("Lien introuvable", 404)
    link.revoked = True
    db.commit()


def resolve(db: Session, token: str) -> ShareLink:
    link = db.execute(select(ShareLink).where(ShareLink.token_hash == hash_secret(token))).scalar_one_or_none()
    if link is None or link.revoked:
        raise AgentError("Lien de partage invalide ou revoque", 404)
    if link.expires_at < utcnow():
        raise AgentError("Ce lien de partage a expire", 410)
    if link.max_downloads and link.downloads >= link.max_downloads:
        raise AgentError("Nombre maximal de telechargements atteint", 410)
    return link


def check_password(link: ShareLink, password: str | None) -> bool:
    return verify_password(password or "", link.password_hash)


def register_download(db: Session, link: ShareLink, ip: str) -> None:
    link.downloads += 1
    db.commit()


def link_status(link: ShareLink) -> str:
    if link.revoked:
        return "revoque"
    if link.expires_at < utcnow():
        return "expire"
    if link.max_downloads and link.downloads >= link.max_downloads:
        return "epuise"
    return "actif"
