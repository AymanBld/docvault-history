"""Depot et traitement des documents dans la zone de travail du tenant."""

from __future__ import annotations

import hashlib
import mimetypes
import re
import threading
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import SessionLocal
from ..envelope import AgentError

from ..models import Counter, DocSource, DocStatus, Document, Tenant, utcnow

from .antivirus import scan_bytes
from .text_utils import safe_filename

from .tenant_config import validate_config

from .ocr import OCRError, detect_language

from .isolation import extract_text_safely
from .ocr import SUPPORTED_IMAGE_TYPES, to_pdf_bytes

from .classifier import category_label, classify

from .extractor import extract_fields

from .text_utils import normalize


ALLOWED_TYPES = {"application/pdf"} | SUPPORTED_IMAGE_TYPES
_reference_lock = threading.Lock()


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def next_reference(db: Session, tenant_id: str) -> str:
    """Reference DCV-AAAA-NNNNNN. Appeler sous `_reference_lock` (unicite garantie aussi par la base).

    Les documents deja archives conservent leur reference d'origine (elle figure dans le nom des fichiers
    archives et sur les pieces transmises) : seules les nouvelles references utilisent le prefixe DCV."""
    year = utcnow().year
    counter = db.execute(
        select(Counter).where(Counter.tenant_id == tenant_id, Counter.year == year).with_for_update()
    ).scalar_one_or_none()
    if counter is None:
        counter = Counter(tenant_id=tenant_id, year=year, value=0)
        db.add(counter)
    counter.value += 1
    db.flush()
    return f"DCV-{year}-{counter.value:06d}"


def get_document(db: Session, tenant_id: str, document_id: str) -> Document:
    """Acces a un document TOUJOURS filtre par tenant : 404 si le document appartient a un autre tenant."""
    doc = db.execute(
        select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if doc is None:
        raise AgentError("Document introuvable", 404)
    return doc


def staging_path(doc: Document) -> Path:
    folder = get_settings().staging_dir / doc.tenant_id
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{doc.id}.bin"


def tenant_config(tenant: Tenant) -> dict:
    return validate_config(None, tenant.config or {})


def _name_key(name: str | None) -> str | None:
    if not name:
        return None
    key = re.sub(r"\b(sarl|eurl|spa|snc|ets|epe|epic|la|le|l)\b", " ", normalize(name))
    key = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", key).strip()
    return key[:80] or None


def invoice_direction(fields: dict, profile: dict) -> str:
    """'vente' si l'entreprise (profil : raison sociale, NIF) est l'emettrice de la facture, sinon 'achat'."""
    own_nif = re.sub(r"\D", "", profile.get("nif_entreprise") or "")
    if own_nif and fields.get("nif_emetteur") == own_nif:
        return "vente"
    own_name = _name_key(profile.get("raison_sociale"))
    return "vente" if own_name and own_name == _name_key(fields.get("emetteur")) else "achat"


def _first_value(fields: dict, *keys: str):
    for key in keys:
        value = fields.get(key)
        if value not in (None, "", False):
            return value
    return None


def parse_date(value) -> date | None:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    m = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def refresh_index(doc: Document) -> None:
    """Met a jour les colonnes indexees et le texte de recherche normalise."""
    f = doc.fields or {}
    number = _first_value(f, "numero")
    doc.doc_number = str(number)[:64] if number else None
    doc.doc_date = parse_date(_first_value(f, "date_document", "date_facture", "date_debut"))
    counterparty = _first_value(f, "emetteur", "fournisseur", "client", "partie_2", "partie_1", "organisme",
                                "beneficiaire", "banque", "salarie")
    if doc.direction == "vente":
        counterparty = _first_value(f, "client") or counterparty
    doc.counterparty = str(counterparty)[:255] if counterparty else None
    amount = _first_value(f, "montant_ttc", "net_a_payer", "montant", "loyer", "salaire", "salaire_base", "solde_final")
    try:
        doc.amount_ttc = float(amount) if amount is not None else None
    except (TypeError, ValueError):
        doc.amount_ttc = None
    doc.nif = _first_value(f, "nif_emetteur", "nif_client")
    doc.expiry_date = parse_date(_first_value(f, "date_fin"))

    def _flat(value) -> str:
        if isinstance(value, list):
            return " ".join(_flat(v) for v in value)
        if isinstance(value, dict):
            return " ".join(_flat(v) for v in value.values())
        return "" if isinstance(value, bool) else str(value)

    doc.search_text = normalize(" ".join(filter(None, [
        doc.reference, doc.filename, category_label(doc.category), doc.subcategory or "",
        " ".join(doc.tags or []), _flat(f), doc.ocr_text or "",
    ])))


def apply_checks(doc: Document) -> None:
    from .validators import run_checks

    doc.checks = run_checks(doc.category, doc.subcategory, doc.fields or {})


def detect_mime(filename: str, content: bytes, declared: str | None) -> str:
    if content[:4] == b"%PDF":
        return "application/pdf"
    signatures = {b"\x89PNG": "image/png", b"\xff\xd8\xff": "image/jpeg", b"II*\x00": "image/tiff",
                  b"MM\x00*": "image/tiff", b"BM": "image/bmp", b"RIFF": "image/webp"}
    for magic, mime in signatures.items():
        if content.startswith(magic):
            return mime
    guessed = mimetypes.guess_type(filename)[0]
    if guessed in ALLOWED_TYPES or declared in ALLOWED_TYPES:
        return "application/octet-stream"  # extension trompeuse : le contenu ne correspond pas
    return declared or guessed or "application/octet-stream"


def ingest_upload(db: Session, tenant: Tenant, filename: str, content: bytes, declared_type: str | None,
                  actor: str, source: str = DocSource.UPLOAD.value, tags: list[str] | None = None,
                  parent: Document | None = None) -> Document:
    settings = get_settings()
    if not content:
        raise AgentError(f"'{filename}' est vide", 400)
    if len(content) > settings.max_upload_bytes:
        raise AgentError(f"'{filename}' depasse la taille maximale ({settings.max_upload_mb} Mo)", 413)
    mime = detect_mime(filename, content, declared_type)
    if mime not in ALLOWED_TYPES:
        raise AgentError(f"'{filename}' : format non pris en charge (PDF, PNG, JPEG, TIFF)", 415)

    scan = scan_bytes(content)
    if scan.status == "infecte":
        raise AgentError(f"'{filename}' a ete bloque par l'antivirus ({scan.detail})", 422)
    if scan.status == "indisponible" and settings.clamav_required:
        raise AgentError("Antivirus indisponible : depot temporairement refuse", 503)

    digest = sha256(content)
    duplicate = db.execute(
        select(Document).where(Document.tenant_id == tenant.id, Document.sha256 == digest)
    ).scalar_one_or_none()
    if duplicate:
        raise AgentError(
            f"'{filename}' est deja archive sous la reference {duplicate.reference}", 409,
            {"document_id": duplicate.id, "reference": duplicate.reference},
        )

    with _reference_lock:
        doc = Document(
            tenant_id=tenant.id, reference=next_reference(db, tenant.id), filename=safe_filename(filename),
            mime_type=mime, size_bytes=len(content), sha256=digest, source=source,
            status=DocStatus.EN_TRAITEMENT.value, tags=sorted({t.strip()[:30] for t in (tags or []) if t.strip()}),
            processing_started_at=utcnow(),
        )
        if parent is not None:
            doc.parent_id = parent.parent_id or parent.id
            doc.version = (parent.version or 1) + 1
        db.add(doc)
        db.flush()
        staging_path(doc).write_bytes(content)
        details = {"fichier": doc.filename, "taille": len(content), "sha256": digest, "origine": source}
        if scan.status != "desactive":
            details["antivirus"] = scan.status
        db.commit()
    return doc


def read_file(doc: Document, version: str = "original", verify: bool = True) -> bytes:
    staging = staging_path(doc)
    if version == "ocr":
        searchable = staging.with_suffix(".ocr.pdf")
        if searchable.exists():
            return searchable.read_bytes()
        raise AgentError("Aucune version OCR cherchable pour ce document", 404)
    if not staging.exists():
        raise AgentError("Fichier indisponible", 404)
    content = staging.read_bytes()
    if verify and sha256(content) != doc.sha256:
        raise AgentError("Integrite compromise : empreinte SHA-256 differente de celle enregistree", 500)
    return content


def process_document_job(tenant_id: str, document_id: str) -> None:
    """Point d'entree de la file de traitement : ouvre sa propre session."""
    with SessionLocal() as db:
        try:
            process_document(db, tenant_id, document_id)
        except AgentError:
            pass  # document supprime entre-temps


def process_document(db: Session, tenant_id: str, document_id: str) -> Document:
    doc = get_document(db, tenant_id, document_id)
    tenant = db.get(Tenant, tenant_id)
    config = tenant_config(tenant)

    try:
        content = read_file(doc, verify=True)
        pdf_bytes = to_pdf_bytes(content, doc.mime_type)
        result = extract_text_safely(pdf_bytes, config["langues_ocr"])
    except (OCRError, AgentError) as exc:
        message = getattr(exc, "message", None) or str(exc)
        doc.status = DocStatus.ERREUR.value
        doc.error = message
        db.commit()
        return doc

    doc.ocr_text = result.text
    doc.ocr_method = result.method
    doc.ocr_confidence = result.confidence
    doc.ocr_langs = result.langs
    doc.page_count = result.page_count
    doc.language = detect_language(result.text)
    classification = classify(result.text, doc.filename)
    doc.category = classification.category
    doc.subcategory = classification.subcategory
    doc.confidence = classification.confidence
    doc.classification_details = {
        **classification.as_dict(), "avertissements": result.warnings,
        "pages": [{"page": p.number, "methode": p.method, "confiance": p.confidence, "strategie": p.strategy,
                   "redressement": p.skew} for p in result.pages],
        "pdf_cherchable": result.searchable_format,
    }
    fields = extract_fields(result.text, classification.category, doc.language)
    doc.fields = fields
    if doc.category == "facture":
        doc.direction = invoice_direction(doc.fields, config)
    apply_checks(doc)
    refresh_index(doc)
    doc.error = None

    if result.searchable_pdf:
        staging_path(doc).with_suffix(".ocr.pdf").write_bytes(result.searchable_pdf)

    doc.status = DocStatus.A_VALIDER.value
    db.commit()
    return doc


def reset_for_reprocess(db: Session, doc: Document, actor: str) -> Document:
    if doc.is_archived:
        raise AgentError("Document archive : lecture seule", 409)
    doc.status = DocStatus.EN_TRAITEMENT.value
    doc.error = None
    doc.processing_started_at = utcnow()
    db.commit()
    return doc
