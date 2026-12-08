"""
Telechargement via un lien de partage (sans compte) : /partage/{jeton}.

Page HTML d'information (reference, taille, expiration), mot de passe si
exige, puis telechargement. Tentatives limitees par adresse IP ; l'integrite
du fichier est verifiee avant chaque envoi ; chaque telechargement est journalise.
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..envelope import AgentError
from ..models import Document
from ..ratelimit import client_ip, limiter
from ..services import pipeline, sharing
from ..i18n import resolve_lang
from .ui import templates  # meme moteur de gabarits (filtres, traductions) que l'interface

router = APIRouter(include_in_schema=False)


def _page(request: Request, status_code: int = 200, **context) -> HTMLResponse:
    return templates.TemplateResponse(request, "share.html", {"lang": resolve_lang(request.cookies.get("lang")), "ctx": None, **context},
                                      status_code=status_code)


@router.get("/partage/{token}", response_class=HTMLResponse)
def share_page(token: str, request: Request, db: Session = Depends(get_db)):
    try:
        link = sharing.resolve(db, token)
    except AgentError as exc:
        return _page(request, exc.status_code, erreur=exc.message, doc=None, link=None)
    doc = db.get(Document, link.document_id)
    return _page(request, doc=doc, link=link, erreur=None, token=token)


@router.post("/partage/{token}")
def share_download(token: str, request: Request, mot_de_passe: str = Form(""), db: Session = Depends(get_db)):
    attempts = limiter("share_password", 10, 300)
    ip = client_ip(request)
    try:
        attempts.check(f"{ip}:{token[:12]}")
        link = sharing.resolve(db, token)
    except AgentError as exc:
        return _page(request, exc.status_code, erreur=exc.message, doc=None, link=None)
    doc = db.get(Document, link.document_id)
    if not sharing.check_password(link, mot_de_passe):
        attempts.hit(f"{ip}:{token[:12]}")
        return _page(request, 403, doc=doc, link=link, token=token, erreur="Mot de passe incorrect.")
    try:
        content = pipeline.read_file(doc)
    except AgentError as exc:
        return _page(request, exc.status_code, doc=doc, link=link, token=token, erreur=exc.message)
    sharing.register_download(db, link, ip)
    return Response(content, media_type=doc.mime_type, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}",
        "X-Content-SHA256": doc.sha256, "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })
