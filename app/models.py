"""
Modele de donnees de l'agent DocVault (schema v1).

Regles d'integrite appliquees au niveau du schema :
  * chaque ligne porte un tenant_id (isolation stricte, index systematique) ;
  * un meme fichier (empreinte SHA-256) ne peut etre archive qu'une fois par tenant ;

Les evolutions de schema passent par les migrations Alembic (app/migrations).
"""
from __future__ import annotations

import enum
import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TenantState(str, enum.Enum):
    RUNNING = "running"
    DEACTIVATED = "deactivated"


class DocStatus(str, enum.Enum):
    EN_TRAITEMENT = "en_traitement"  # OCR / classification en cours
    A_VALIDER = "a_valider"          # validation humaine requise (ou archivage differe)
    ARCHIVE = "archive"              # archive definitivement (lecture seule)
    ERREUR = "erreur"                # echec du traitement (details dans `error`)


class DocSource(str, enum.Enum):
    UPLOAD = "upload"    # depose depuis l'interface ou l'API
    BUS = "bus"          # recu du bus d'echange du noyau (objet facture)
    EMAIL = "email"      # piece jointe recue par e-mail (IMAP)
    DOSSIER = "dossier"  # depose dans le dossier surveille Nextcloud
    VERSION = "version"  # nouvelle version d'un document existant
    SCISSION = "scission"  # issu du decoupage d'un PDF multi-documents


class Tenant(Base):
    """Une entreprise ayant active l'agent (identifiant = company_id du noyau)."""
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    api_key: Mapped[str] = mapped_column(String(255), index=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(16), default=TenantState.RUNNING.value)
    activated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    documents: Mapped[list["Document"]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan", passive_deletes=True
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sha256", name="uq_document_tenant_sha256"),
        UniqueConstraint("tenant_id", "source", "external_ref", name="uq_document_tenant_source_ref"),
        UniqueConstraint("tenant_id", "reference", name="uq_document_tenant_reference"),
        Index("ix_documents_tenant_category", "tenant_id", "category"),
        Index("ix_documents_tenant_status", "tenant_id", "status"),
        Index("ix_documents_tenant_date", "tenant_id", "doc_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    reference: Mapped[str] = mapped_column(String(32), nullable=False)  # reference lisible DCV-2026-000123

    # Fichier
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), default="application/pdf")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(16), default=DocSource.UPLOAD.value)
    external_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)  # external_id du bus
    bus_version: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Resultats du traitement
    status: Mapped[str] = mapped_column(String(16), default=DocStatus.EN_TRAITEMENT.value)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    subcategory: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    classification_details: Mapped[dict] = mapped_column(JSON, default=dict)
    ocr_method: Mapped[str | None] = mapped_column(String(16), nullable=True)  # natif | ocr | mixte
    ocr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    ocr_langs: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ocr_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    fields: Mapped[dict] = mapped_column(JSON, default=dict)       # metadonnees extraites / corrigees
    checks: Mapped[dict] = mapped_column(JSON, default=dict)       # controles de conformite
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)  # texte normalise pour la recherche
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Index denormalises pour la recherche multicritere (< 1 s)
    doc_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    doc_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    counterparty: Mapped[str | None] = mapped_column(String(255), nullable=True)
    amount_ttc: Mapped[float | None] = mapped_column(Numeric(16, 2), nullable=True)
    nif: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Archivage
    storage_backend: Mapped[str | None] = mapped_column(String(16), nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    ocr_pdf_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    related_document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    validated_by: Mapped[str | None] = mapped_column(String(32), nullable=True)  # auto | utilisateur | noyau

    tenant: Mapped[Tenant] = relationship(back_populates="documents")

    @property
    def is_archived(self) -> bool:
        return self.status == DocStatus.ARCHIVE.value



class Counter(Base):
    """Compteur sequentiel par tenant et par annee pour les references DCV-AAAA-NNNNNN."""
    __tablename__ = "counters"

    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(Base):
    """Journal des operations effectuees pour une entreprise."""
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), ForeignKey("tenants.id", ondelete="CASCADE"))
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(48))
    actor: Mapped[str | None] = mapped_column(String(32), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
