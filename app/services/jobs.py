"""
File de traitement des documents.

* Les traitements (OCR, classification, archivage) s'executent dans un pool
  de threads dedie, hors des requetes HTTP.
* L'etat de la file est la base de donnees elle-meme (statut
  "en_traitement") : apres un redemarrage ou un plantage, `recover()`
  remet automatiquement en file les documents restes en cours. Aucun
  document ne peut rester bloque.
* PROCESS_INLINE=true execute les traitements immediatement (tests).
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor

from sqlalchemy import select

from ..config import get_settings
from ..database import SessionLocal
from ..models import DocStatus, Document

log = logging.getLogger("docvault.jobs")

_executor: ThreadPoolExecutor | None = None
_pending: set[str] = set()
_lock = threading.Lock()


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ThreadPoolExecutor(max_workers=max(1, get_settings().workers), thread_name_prefix="docvault-ocr")
    return _executor


def _run(tenant_id: str, document_id: str) -> None:
    from .pipeline import process_document_job

    try:
        process_document_job(tenant_id, document_id)
    except Exception:  # un echec ne doit jamais tuer le pool
        log.exception("Echec du traitement d'un document")
    finally:
        with _lock:
            _pending.discard(document_id)


def submit(tenant_id: str, document_id: str) -> Future | None:
    if get_settings().process_inline:
        _run(tenant_id, document_id)
        return None
    with _lock:
        if document_id in _pending:
            return None
        _pending.add(document_id)
    return _get_executor().submit(_run, tenant_id, document_id)


def queue_size() -> int:
    with _lock:
        return len(_pending)


def recover() -> int:
    """Remet en file les documents restes "en_traitement" (arret brutal, redemarrage)."""
    with SessionLocal() as db:
        stuck = db.execute(
            select(Document.tenant_id, Document.id).where(Document.status == DocStatus.EN_TRAITEMENT.value)
        ).all()
    for tenant_id, document_id in stuck:
        submit(tenant_id, document_id)
    if stuck:
        log.info("%d document(s) remis en file apres redemarrage", len(stuck))
    return len(stuck)


def shutdown() -> None:
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None
