"""Pagination and response shapes shared by the document API and workspace."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Document


@dataclass
class SearchQuery:
    page: int = 1
    par_page: int = 20


def search_documents(db: Session, tenant_id: str, query: SearchQuery) -> dict:
    stmt = select(Document).where(Document.tenant_id == tenant_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    page, per_page = max(1, query.page), max(1, min(query.par_page, 200))
    rows = db.scalars(stmt.order_by(Document.created_at.desc(), Document.id)
                      .offset((page - 1) * per_page).limit(per_page)).all()
    return {"items": list(rows), "total": total, "page": page, "par_page": per_page,
            "pages": max(1, -(-total // per_page)), "suggestion": None, "interpretation": [], "termes": []}


def document_summary(doc: Document) -> dict:
    return {"id": doc.id, "reference": doc.reference, "fichier": doc.filename, "statut": doc.status,
            "source": doc.source, "categorie": doc.category, "taille": doc.size_bytes, "pages": doc.page_count,
            "cree_le": doc.created_at, "archive_le": doc.archived_at, "etiquettes": doc.tags or []}


def document_detail(doc: Document) -> dict:
    return {**document_summary(doc), "type_mime": doc.mime_type, "sha256": doc.sha256,
            "metadonnees": doc.fields or {}, "controles": doc.checks or {},
            "archive": {"stockage": doc.storage_backend, "chemin": doc.storage_path, "valide_par": doc.validated_by},
            "erreur": doc.error}
