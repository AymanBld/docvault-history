"""First tenant-scoped endpoints for PDF deposits and retrieval."""
from __future__ import annotations

import hashlib
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import get_db
from ..envelope import AgentError, ok
from ..models import Counter, DocStatus, Document, utcnow
from ..security import TenantContext, require_tenant
from ..services.tenant_config import validate_config
from ..services.storage import StorageError, get_storage, tenant_prefix
from ..services.exports import documents_csv
from ..services import lifecycle, sharing
from ..services.search import SearchQuery, document_detail, document_summary, normalize, search_documents, snippet

router = APIRouter(prefix="/api/v1", tags=["Documents"])
MAX_FILES_PER_UPLOAD = 20
_reference_lock = Lock()


def _doc(db: Session, ctx: TenantContext, document_id: str) -> Document:
    doc = db.scalar(select(Document).where(Document.tenant_id == ctx.id, Document.id == document_id))
    if doc is None:
        raise AgentError("Document introuvable", 404)
    return doc


def _staging_path(doc: Document) -> Path:
    root = get_settings().staging_dir.resolve()
    target = (root / doc.tenant_id / f"{doc.id}.bin").resolve()
    if root not in target.parents:
        raise AgentError("Chemin de depot invalide", 400)
    return target


def _reference(db: Session, tenant_id: str) -> str:
    year = utcnow().year
    counter = db.scalar(select(Counter).where(Counter.tenant_id == tenant_id, Counter.year == year).with_for_update())
    if counter is None:
        counter = Counter(tenant_id=tenant_id, year=year, value=0)
        db.add(counter)
    counter.value += 1
    return f"DCV-{year}-{counter.value:06d}"


def _ingest(db: Session, ctx: TenantContext, filename: str, content: bytes, tags: list[str], parent: Document | None = None) -> Document:
    if not content.startswith(b"%PDF-"):
        raise AgentError("Seuls les fichiers PDF sont acceptes", 400)
    if len(content) > get_settings().max_upload_bytes:
        raise AgentError("Fichier trop volumineux", 413)
    digest = hashlib.sha256(content).hexdigest()
    filename = (filename.replace("\\", "/").split("/")[-1] or "document.pdf")[:255]
    with _reference_lock:
        if db.scalar(select(Document.id).where(Document.tenant_id == ctx.id, Document.sha256 == digest)):
            raise AgentError("Document deja depose", 409)
        doc = Document(
            tenant_id=ctx.id, reference=_reference(db, ctx.id), filename=filename,
            mime_type="application/pdf", size_bytes=len(content), sha256=digest,
            status=DocStatus.A_VALIDER.value, tags=tags, search_text=filename.lower(),
            parent_id=(parent.parent_id or parent.id) if parent else None,
            version=parent.version + 1 if parent else 1, source="version" if parent else "upload",
        )
        db.add(doc)
        target = None
        try:
            db.flush()
            target = _staging_path(doc)
            target.parent.mkdir(parents=True, exist_ok=True)
            _staging_path(doc).write_bytes(content)
            if parent:
                parent.superseded_by = doc.id
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if target is not None:
                target.unlink(missing_ok=True)
            raise AgentError("Conflit lors du depot", 409) from exc
        except OSError as exc:
            db.rollback()
            if target is not None:
                target.unlink(missing_ok=True)
            raise AgentError("Impossible de conserver le fichier", 503) from exc
    return doc


@router.post("/documents")
async def upload_documents(
    files: list[UploadFile] = File(...),
    etiquettes: str = Form(""),
    ctx: TenantContext = Depends(require_tenant),
    db: Session = Depends(get_db),
):
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise AgentError(f"{MAX_FILES_PER_UPLOAD} fichiers maximum par depot", 400)
    tags = [tag.strip() for tag in etiquettes.split(",") if tag.strip()]
    accepted, rejected = [], []
    for upload in files:
        content = await upload.read(get_settings().max_upload_bytes + 1)
        try:
            accepted.append(document_summary(_ingest(db, ctx, upload.filename or "document.pdf", content, tags)))
        except AgentError as exc:
            db.rollback()
            rejected.append({"fichier": upload.filename, "erreur": exc.message})
    if not accepted and rejected:
        raise AgentError(rejected[0]["erreur"], 400, {"acceptes": [], "refuses": rejected})
    return ok({"acceptes": accepted, "refuses": rejected})


def build_query(params: dict) -> SearchQuery:
    def _f(v):
        try:
            return float(str(v).replace(" ", "").replace(",", ".")) if v not in (None, "") else None
        except ValueError:
            return None

    def _d(v):
        try:
            return date.fromisoformat(v) if v else None
        except (TypeError, ValueError):
            return None

    return SearchQuery(
        q=params.get("q") or None, categorie=params.get("categorie") or None, statut=params.get("statut") or None,
        source=params.get("source") or None, date_min=_d(params.get("date_min")), date_max=_d(params.get("date_max")),
        montant_min=_f(params.get("montant_min")), montant_max=_f(params.get("montant_max")),
        tiers=params.get("tiers") or None, nif=params.get("nif") or None, numero=params.get("numero") or None,
        sens=params.get("sens") or None,
        etiquette=params.get("etiquette") or None, workflow=params.get("circuit") or None,
        doublons=params.get("doublons") in ("1", "true", "on"), expire=params.get("expire") in ("1", "true", "on"),
        toutes_versions=params.get("versions") in ("1", "true", "on"), tri=params.get("tri") or "recent",
        page=max(1, int(params.get("page") or 1)), par_page=max(1, min(int(params.get("par_page") or 20), 200)),
        intelligent=params.get("intelligent", "1") not in ("0", "false"),
    )


@router.get("/documents")
def list_documents(request: Request, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    params = dict(request.query_params)
    for key in ("page", "par_page"):
        if key in params and (not params[key].isdigit() or int(params[key]) < 1):
            raise AgentError(f"Parametre '{key}' invalide", 422)
    result = search_documents(db, ctx.id, build_query(params))
    items = []
    for d in result["items"]:
        summary = document_summary(d)
        summary["extrait"] = snippet(d.ocr_text, result["termes"])
        items.append(summary)
    result["items"] = items
    return ok(result)


@router.get("/documents/export.csv")
def export_documents(request: Request, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    query = build_query({**request.query_params, "par_page": "200", "page": "1"})
    result = search_documents(db, ctx.id, query)
    return Response(documents_csv(result["items"]), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="documents.csv"', "Cache-Control": "private, no-store",
    })


@router.get("/documents/{document_id}")
def get_document(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(document_detail(_doc(db, ctx, document_id)))


def _read_file(doc: Document) -> bytes:
    try:
        content = (get_storage().get(doc.storage_path) if doc.storage_path else _staging_path(doc).read_bytes())
    except (FileNotFoundError, StorageError) as exc:
        raise AgentError("Fichier introuvable", 404) from exc
    if hashlib.sha256(content).hexdigest() != doc.sha256:
        raise AgentError("Le fichier ne correspond plus a son empreinte", 409)
    return content


def _archive(db: Session, doc: Document, actor: str) -> Document:
    if doc.is_archived:
        return doc
    content = _read_file(doc)
    storage = get_storage()
    prefix = tenant_prefix(doc.tenant_id)
    key = f"{prefix}/{doc.created_at:%Y/%m}/{doc.reference}_{doc.filename}"
    try:
        storage.put(key, content, doc.mime_type)
        if hashlib.sha256(storage.get(key)).hexdigest() != doc.sha256:
            raise StorageError("L'empreinte de l'archive diverge")
    except (OSError, StorageError) as exc:
        try:
            storage.delete(key)
        except (OSError, StorageError):
            pass
        raise AgentError("Impossible de verifier le stockage de l'archive", 503) from exc
    doc.storage_backend = storage.name
    doc.storage_path = key
    doc.status = DocStatus.ARCHIVE.value
    doc.archived_at = utcnow()
    doc.validated_by = actor
    doc.retention_until = date.today() + timedelta(days=3650)
    db.commit()
    _staging_path(doc).unlink(missing_ok=True)
    return doc


def _delete(db: Session, doc: Document) -> None:
    if doc.is_archived:
        raise AgentError("Un document archive ne peut pas etre supprime", 409)
    _staging_path(doc).unlink(missing_ok=True)
    db.delete(doc)
    db.commit()


@router.post("/documents/{document_id}/archive")
def archive(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(document_detail(_archive(db, _doc(db, ctx, document_id), ctx.actor)))


@router.get("/documents/{document_id}/integrity")
def integrity(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    content = _read_file(doc)
    return ok({"integre": True, "sha256_attendu": doc.sha256, "sha256_calcule": hashlib.sha256(content).hexdigest()})


@router.get("/documents/{document_id}/file")
def download(document_id: str, inline: bool = False, ctx: TenantContext = Depends(require_tenant),
             db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    content = _read_file(doc)
    disposition = "inline" if inline else "attachment"
    return Response(content, media_type=doc.mime_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(doc.filename)}",
        "X-Content-SHA256": doc.sha256, "X-Integrity": "verified",
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.post("/documents/{document_id}/versions")
async def new_version(document_id: str, file: UploadFile = File(...), ctx: TenantContext = Depends(require_tenant),
                      db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    if doc.superseded_by:
        raise AgentError("Une version plus recente existe", 409)
    new = _ingest(db, ctx, file.filename or doc.filename, await file.read(), doc.tags, parent=doc)
    return ok(document_summary(new))


@router.get("/documents/{document_id}/versions")
def versions(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    root = doc.parent_id or doc.id
    rows = db.execute(select(Document).where(Document.tenant_id == ctx.id,
                                             or_(Document.id == root, Document.parent_id == root))
                      .order_by(Document.version)).scalars()
    return ok([document_summary(d) for d in rows])


@router.delete("/documents/{document_id}")
def delete(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    ctx.require("delete")
    _delete(db, _doc(db, ctx, document_id))
    return ok({"supprime": True})


@router.post("/documents/{document_id}/workflow")
def workflow(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
             db: Session = Depends(get_db)):
    doc = lifecycle.apply_workflow(db, ctx, _doc(db, ctx, document_id), str(body.get("action", "")),
                                   body.get("commentaire"))
    return ok(document_summary(doc))



@router.put("/documents/{document_id}/tags")
def tags(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
         db: Session = Depends(get_db)):
    values = body.get("etiquettes") or []
    if not isinstance(values, list):
        raise AgentError("'etiquettes' doit etre une liste", 422)
    return ok(document_summary(lifecycle.set_tags(db, ctx, _doc(db, ctx, document_id), values)))


@router.get("/documents/{document_id}/comments")
def comments(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    _doc(db, ctx, document_id)
    return ok([{"id": c.id, "auteur": c.author, "texte": c.text, "date": c.created_at}
               for c in lifecycle.list_comments(db, ctx.id, document_id)])


@router.post("/documents/{document_id}/comments")
def add_comment(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
                db: Session = Depends(get_db)):
    c = lifecycle.add_comment(db, ctx, _doc(db, ctx, document_id), str(body.get("texte", "")))
    return ok({"id": c.id, "auteur": c.author, "texte": c.text, "date": c.created_at})


@router.post("/documents/{document_id}/legal-hold")
def legal_hold(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
               db: Session = Depends(get_db)):
    doc = lifecycle.set_legal_hold(db, ctx, _doc(db, ctx, document_id), bool(body.get("actif")), body.get("motif"))
    return ok({"gel_juridique": doc.legal_hold})


@router.post("/documents/{document_id}/destroy")
def destroy(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
            db: Session = Depends(get_db)):
    return ok(lifecycle.destroy_document(db, ctx, _doc(db, ctx, document_id), str(body.get("confirmation", ""))))


def _share_json(link, token: str | None = None) -> dict:
    settings = get_settings()
    data = {"id": link.id, "expire_le": link.expires_at, "telechargements": link.downloads, "max": link.max_downloads,
            "mot_de_passe": bool(link.password_hash), "cree_par": link.created_by, "statut": sharing.link_status(link)}
    if token:
        data["url"] = f"{settings.public_url}/partage/{token}" if settings.public_url else f"/partage/{token}"
    return data


@router.post("/documents/{document_id}/shares")
def create_share(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
                 db: Session = Depends(get_db)):
    max_days = validate_config({}, ctx.tenant.config)["duree_max_partage_jours"]
    link, token = sharing.create_link(db, ctx, _doc(db, ctx, document_id), int(body.get("jours") or 7),
                                      body.get("mot_de_passe") or None, body.get("max_telechargements"), max_days)
    return ok(_share_json(link, token))


@router.get("/documents/{document_id}/shares")
def list_shares(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    _doc(db, ctx, document_id)
    return ok([_share_json(link) for link in sharing.list_links(db, ctx.id, document_id)])


@router.delete("/shares/{link_id}")
def revoke_share(link_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    ctx.require("revoke_share")
    sharing.revoke(db, ctx, link_id)
    return ok({"revoque": True})


@router.post("/documents/bulk")
def bulk(body: dict = Body(...), ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    ids = body.get("ids") or []
    action = body.get("action")
    if not isinstance(ids, list) or not ids or len(ids) > 200:
        raise AgentError("Selection invalide (1 a 200 documents)", 422)
    if action not in {"archiver", "etiqueter", "supprimer"}:
        raise AgentError("Action groupee inconnue", 422)
    if action == "supprimer":
        ctx.require("delete")
    done, errors = [], []
    for document_id in ids:
        try:
            doc = _doc(db, ctx, str(document_id))
            if action == "archiver":
                _archive(db, doc, ctx.actor)
            elif action == "etiqueter":
                lifecycle.set_tags(db, ctx, doc, sorted(set((doc.tags or []) + list(body.get("etiquettes") or []))))
            elif action == "supprimer":
                _delete(db, doc)
            done.append(document_id)
        except AgentError as exc:
            db.rollback()
            errors.append({"id": document_id, "erreur": exc.message})
    return ok({"traites": done, "erreurs": errors})


@router.patch("/documents/{document_id}")
def patch_document(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
                   db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    incoming = body.get("metadonnees")
    if incoming is not None and not isinstance(incoming, dict):
        raise AgentError("'metadonnees' doit etre un objet", 422)
    category = body.get("categorie")
    if category is not None and (not isinstance(category, str) or not category or len(category) > 32):
        raise AgentError("Categorie invalide", 422)

    current = dict(doc.fields or {})
    changes = {}
    for name, value in (incoming or {}).items():
        if current.get(name) != value:
            changes[name] = {"avant": current.get(name), "apres": value}
            current[name] = value
    if category is not None and category != doc.category:
        changes["categorie"] = {"avant": doc.category, "apres": category}
        doc.category = category
    if changes:
        doc.fields = current
        doc.search_text = normalize(" ".join([doc.filename, doc.ocr_text or "", *(str(value) for value in current.values()),
                                               *(doc.tags or [])]))
        doc.metadata_history = (doc.metadata_history or []) + [{
            "date": utcnow().isoformat(), "acteur": ctx.user_label or ctx.actor, "changements": changes,
        }]
        db.commit()
    return ok(document_detail(doc))
