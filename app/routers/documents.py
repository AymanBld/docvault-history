"""
API documents (JSON, enveloppe standard), authentifiee par tenant
(Bearer tenant_api_key + X-Tenant-Id, ou session de l'interface).

Cycle principal
    POST   /api/v1/documents                       depot (un ou plusieurs fichiers)
    GET    /api/v1/documents                       recherche (multicritere, langage naturel, tolerance aux fautes)
    GET    /api/v1/documents/{id}                  detail
    PATCH  /api/v1/documents/{id}                  correction categorie / metadonnees
    POST   /api/v1/documents/{id}/archive          validation humaine + archivage
    POST   /api/v1/documents/{id}/reprocess        relancer l'OCR
    POST   /api/v1/documents/{id}/split            decouper un PDF multi-documents
    POST   /api/v1/documents/{id}/versions         deposer une nouvelle version
    DELETE /api/v1/documents/{id}                  suppression (non archive)
Consultation
    GET    /api/v1/documents/{id}/file             telechargement (controle d'integrite)
    GET    /api/v1/documents/{id}/pages/{n}        page en PNG (visionneuse)
    GET    /api/v1/documents/{id}/locate?champ=    position d'une metadonnee dans le document
    GET    /api/v1/documents/{id}/integrity | /versions | /matching
Gestion
    POST   /api/v1/documents/{id}/workflow | /legal-hold | /destroy
    PUT    /api/v1/documents/{id}/tags
    GET/POST /api/v1/documents/{id}/comments
    GET/POST /api/v1/documents/{id}/shares, DELETE /api/v1/shares/{id}
    POST   /api/v1/documents/bulk                  actions groupees
    GET    /api/v1/events                          suivi en direct (Server-Sent Events)
"""
from __future__ import annotations

import asyncio
import json
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import SessionLocal, get_db
from ..envelope import AgentError, ok
from ..models import DocStatus, Document
from ..security import TenantContext, require_tenant
from ..services import jobs, lifecycle, pipeline, sharing, viewer
from ..services.bus import matching_for
from ..services.classifier import CATEGORIES
from ..services.search import (
    SearchQuery, document_detail, document_summary, search_documents, snippet,
)

router = APIRouter(prefix="/api/v1", tags=["Documents"])
MAX_FILES_PER_UPLOAD = 20


def _doc(db: Session, ctx: TenantContext, document_id: str) -> Document:
    return pipeline.get_document(db, ctx.id, document_id)


@router.get("/categories")
def categories(ctx: TenantContext = Depends(require_tenant)):
    return ok([{"code": c.code, "libelle": c.label, "icone": c.icon, "dossier": c.folder} for c in CATEGORIES.values()])


@router.post("/documents")
async def upload_documents(
    files: list[UploadFile] = File(...),
    etiquettes: str = Form(""),
    ctx: TenantContext = Depends(require_tenant),
    db: Session = Depends(get_db),
):
    if len(files) > MAX_FILES_PER_UPLOAD:
        raise AgentError(f"{MAX_FILES_PER_UPLOAD} fichiers maximum par depot", 400)
    tags = [t for t in etiquettes.split(",") if t.strip()]
    accepted, rejected = [], []
    for upload in files:
        content = await upload.read()
        try:
            doc = pipeline.ingest_upload(db, ctx.tenant, upload.filename or "document", content,
                                         upload.content_type, ctx.actor, tags=tags)
        except AgentError as exc:
            db.rollback()
            rejected.append({"fichier": upload.filename, "erreur": exc.message, **(exc.data or {})})
            continue
        accepted.append(document_summary(doc))
    for item in accepted:
        jobs.submit(ctx.id, item["id"])
    if accepted:
        accepted = [document_summary(pipeline.get_document(db, ctx.id, a["id"])) for a in accepted]
    if not accepted and rejected:
        raise AgentError(rejected[0]["erreur"] if len(rejected) == 1 else "Aucun fichier accepte", 400,
                         {"acceptes": [], "refuses": rejected})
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


@router.get("/documents/{document_id}")
def get_document(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(document_detail(_doc(db, ctx, document_id)))


@router.patch("/documents/{document_id}")
def patch_document(document_id: str, body: dict = Body(...), ctx: TenantContext = Depends(require_tenant),
                   db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    fields = body.get("metadonnees")
    if fields is not None and not isinstance(fields, dict):
        raise AgentError("'metadonnees' doit etre un objet", 422)
    doc = pipeline.update_document(db, doc, ctx.user_label or ctx.actor, category=body.get("categorie"), fields=fields)
    return ok(document_detail(doc))


@router.post("/documents/{document_id}/archive")
def archive(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(document_detail(pipeline.validate_and_archive(db, _doc(db, ctx, document_id), ctx.actor)))


@router.post("/documents/{document_id}/reprocess")
def reprocess(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    if doc.source == "bus":
        raise AgentError("Une facture recue du noyau n'a pas de traitement OCR", 409)
    doc = pipeline.reset_for_reprocess(db, doc, ctx.actor)
    jobs.submit(ctx.id, doc.id)
    return ok(document_summary(pipeline.get_document(db, ctx.id, doc.id)))


@router.post("/documents/{document_id}/split")
def split(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    parts = pipeline.split_document(db, ctx.tenant, _doc(db, ctx, document_id), ctx.actor)
    for part in parts:
        jobs.submit(ctx.id, part.id)
    return ok({"parties": [document_summary(pipeline.get_document(db, ctx.id, p.id)) for p in parts]})


@router.post("/documents/{document_id}/versions")
async def new_version(document_id: str, file: UploadFile = File(...), ctx: TenantContext = Depends(require_tenant),
                      db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    new = pipeline.create_version(db, ctx.tenant, doc, file.filename or doc.filename, await file.read(),
                                  file.content_type, ctx.actor)
    jobs.submit(ctx.id, new.id)
    return ok(document_summary(pipeline.get_document(db, ctx.id, new.id)))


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
    pipeline.delete_document(db, _doc(db, ctx, document_id), ctx.actor)
    return ok({"supprime": True})


@router.get("/documents/{document_id}/file")
def download(document_id: str, version: str = Query("original", pattern="^(original|ocr)$"), inline: bool = False,
             ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    content = pipeline.read_file(doc, version=version)
    filename = doc.filename if version == "original" else f"{doc.reference}_ocr.pdf"
    mime = doc.mime_type if version == "original" else "application/pdf"
    return Response(content, media_type=mime, headers={
        "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(filename)}",
        "X-Content-SHA256": pipeline.sha256(content),
        "X-Integrity": "verified" if version == "original" else "n/a",
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


@router.get("/documents/{document_id}/pages")
def pages(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    return ok({"pages": viewer.page_count(doc)})


@router.get("/documents/{document_id}/pages/{number}")
def page_image(document_id: str, number: int, zoom: float = 1.4, ctx: TenantContext = Depends(require_tenant),
               db: Session = Depends(get_db)):
    png = viewer.render_page(_doc(db, ctx, document_id), number, zoom)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


@router.get("/documents/{document_id}/locate")
def locate(document_id: str, champ: str | None = None, valeur: str | None = None,
           ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    doc = _doc(db, ctx, document_id)
    value = (doc.fields or {}).get(champ) if champ else valeur
    return ok({"zones": viewer.locate(doc, value)})


@router.get("/documents/{document_id}/integrity")
def integrity(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(pipeline.verify_integrity(db, _doc(db, ctx, document_id), ctx.actor))



@router.get("/documents/{document_id}/matching")
def matching(document_id: str, ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    return ok(matching_for(db, _doc(db, ctx, document_id)))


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
    max_days = pipeline.tenant_config(ctx.tenant)["duree_max_partage_jours"]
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
    if action not in {"archiver", "etiqueter", "supprimer", "retraiter"}:
        raise AgentError("Action groupee inconnue", 422)
    if action == "supprimer":
        ctx.require("delete")
    done, errors = [], []
    for document_id in ids:
        try:
            doc = _doc(db, ctx, str(document_id))
            if action == "archiver":
                pipeline.validate_and_archive(db, doc, ctx.actor)
            elif action == "etiqueter":
                lifecycle.set_tags(db, ctx, doc, sorted(set((doc.tags or []) + list(body.get("etiquettes") or []))))
            elif action == "supprimer":
                pipeline.delete_document(db, doc, ctx.actor)
            elif action == "retraiter":
                pipeline.reset_for_reprocess(db, doc, ctx.actor)
                jobs.submit(ctx.id, doc.id)
            done.append(document_id)
        except AgentError as exc:
            db.rollback()
            errors.append({"id": document_id, "erreur": exc.message})
    return ok({"traites": done, "erreurs": errors})


@router.get("/events")
async def events(request: Request, ctx: TenantContext = Depends(require_tenant)):
    """Flux SSE : statut des documents modifies (suivi en direct dans l'interface)."""
    tenant_id = ctx.id

    def snapshot() -> dict:
        with SessionLocal() as db:
            rows = db.execute(select(Document.id, Document.status, Document.updated_at).where(
                Document.tenant_id == tenant_id, Document.updated_at.is_not(None))
                .order_by(Document.updated_at.desc()).limit(200)).all()
        return {doc_id: f"{status}|{updated}" for doc_id, status, updated in rows}

    async def stream():
        previous = await asyncio.to_thread(snapshot)
        yield "retry: 3000\n\n"
        for _ in range(600):  # 20 minutes maximum, le navigateur se reconnecte ensuite
            if await request.is_disconnected():
                break
            await asyncio.sleep(2)
            current = await asyncio.to_thread(snapshot)
            changed = [doc_id for doc_id, state in current.items() if previous.get(doc_id) != state]
            if changed:
                with SessionLocal() as db:
                    docs = db.execute(select(Document).where(Document.id.in_(changed[:50]),
                                                             Document.tenant_id == tenant_id)).scalars().all()
                    payload = [document_summary(d) for d in docs]
                yield f"event: documents\ndata: {json.dumps(payload, default=str)}\n\n"
            else:
                yield ": ping\n\n"
            previous = current

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/queue")
def queue(ctx: TenantContext = Depends(require_tenant), db: Session = Depends(get_db)):
    pending = db.execute(select(Document.id).where(Document.tenant_id == ctx.id,
                                                   Document.status == DocStatus.EN_TRAITEMENT.value)).scalars().all()
    return ok({"en_traitement": len(pending)})
