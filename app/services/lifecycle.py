"""
Cycle de vie des documents (apres l'archivage).

* Circuit d'approbation des factures d'achat :
      a_approuver -> approuvee -> bon_a_payer -> payee   (ou rejetee)
  Approuver, emettre le bon a payer et marquer payee sont reserves a
  l'administrateur de l'entreprise. Chaque etape est tracee (qui, quand, motif).
* Etiquettes et commentaires (collaboration).
* Conservation legale : date de fin de conservation calculee a l'archivage,
  gel juridique (empeche toute destruction), destruction controlee des
  documents arrives a echeance (administrateur, journalisee).

Ces informations de gestion ne modifient pas le fichier archive : son
integrite (SHA-256) est preservee.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..envelope import AgentError
from ..models import Comment, Document, Workflow, utcnow
from ..security import TenantContext
from .storage import StorageError, get_storage

WORKFLOW_LABELS = {
    Workflow.A_APPROUVER.value: "A approuver", Workflow.APPROUVEE.value: "Approuvee",
    Workflow.BON_A_PAYER.value: "Bon a payer", Workflow.PAYEE.value: "Payee", Workflow.REJETEE.value: "Rejetee",
}
TRANSITIONS = {
    "approuver": ({None, Workflow.A_APPROUVER.value}, Workflow.APPROUVEE.value),
    "rejeter": ({None, Workflow.A_APPROUVER.value, Workflow.APPROUVEE.value}, Workflow.REJETEE.value),
    "bon_a_payer": ({Workflow.APPROUVEE.value}, Workflow.BON_A_PAYER.value),
    "payer": ({None, Workflow.APPROUVEE.value, Workflow.BON_A_PAYER.value, Workflow.A_APPROUVER.value}, Workflow.PAYEE.value),
    "soumettre": ({None, Workflow.REJETEE.value}, Workflow.A_APPROUVER.value),
}


def apply_workflow(db: Session, ctx: TenantContext, doc: Document, action: str, comment: str | None = None) -> Document:
    if doc.category != "facture":
        raise AgentError("Le circuit d'approbation concerne uniquement les factures", 409)
    if action not in TRANSITIONS:
        raise AgentError("Action inconnue", 422)
    if action != "soumettre":
        ctx.require("approve")
    allowed, target = TRANSITIONS[action]
    if doc.workflow_status not in allowed:
        raise AgentError(f"Action impossible depuis l'etat « {WORKFLOW_LABELS.get(doc.workflow_status, 'aucun')} »", 409)
    if action == "rejeter" and not (comment or "").strip():
        raise AgentError("Indiquez le motif du rejet", 422)
    doc.workflow_status = target
    if comment:
        db.add(Comment(tenant_id=ctx.id, document_id=doc.id, author=ctx.user_label or ctx.actor,
                       text=f"[{WORKFLOW_LABELS[target]}] {comment.strip()[:1000]}"))
    db.commit()
    return doc



def set_tags(db: Session, ctx: TenantContext, doc: Document, tags: list[str]) -> Document:
    clean = sorted({str(t).strip().lower()[:30] for t in tags if str(t).strip()})[:15]
    from .pipeline import refresh_index

    doc.tags = clean
    refresh_index(doc)
    db.commit()
    return doc


def add_comment(db: Session, ctx: TenantContext, doc: Document, text: str) -> Comment:
    text = (text or "").strip()
    if not text:
        raise AgentError("Commentaire vide", 422)
    comment = Comment(tenant_id=ctx.id, document_id=doc.id, author=(ctx.user_label or ctx.actor)[:80], text=text[:2000])
    db.add(comment)
    db.commit()
    return comment


def list_comments(db: Session, tenant_id: str, document_id: str) -> list[Comment]:
    return list(db.execute(select(Comment).where(Comment.tenant_id == tenant_id, Comment.document_id == document_id)
                           .order_by(Comment.created_at)).scalars())


def set_legal_hold(db: Session, ctx: TenantContext, doc: Document, hold: bool, reason: str | None) -> Document:
    ctx.require("legal_hold")
    doc.legal_hold = bool(hold)
    db.commit()
    return doc


def expired_documents(db: Session, tenant_id: str) -> list[Document]:
    return list(db.execute(select(Document).where(
        Document.tenant_id == tenant_id, Document.retention_until.is_not(None),
        Document.retention_until <= date.today(), Document.legal_hold.is_(False),
    ).order_by(Document.retention_until)).scalars())


def destroy_document(db: Session, ctx: TenantContext, doc: Document, confirmation: str) -> dict:
    """Destruction definitive d'un document dont la duree de conservation est echue."""
    ctx.require("destroy")
    if doc.legal_hold:
        raise AgentError("Document sous gel juridique : destruction interdite", 409)
    if not doc.retention_until or doc.retention_until > date.today():
        raise AgentError("La duree de conservation de ce document n'est pas echue", 409)
    if confirmation != doc.reference:
        raise AgentError("Confirmation invalide : saisissez la reference du document", 422)
    storage = get_storage()
    for path in filter(None, [doc.storage_path, doc.ocr_pdf_path]):
        try:
            storage.delete(path)
        except StorageError as exc:
            raise AgentError(f"Destruction impossible : {exc}", 502)
    db.query(Comment).filter(Comment.document_id == doc.id, Comment.tenant_id == ctx.id).delete()
    reference = doc.reference
    db.delete(doc)
    db.commit()
    return {"detruit": True, "reference": reference, "date": utcnow().isoformat() + "Z"}
