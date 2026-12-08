"""
Pipeline documentaire de l'agent DocVault.

    depot (antivirus, empreinte)  ->  OCR isole (Tesseract)  ->  classification
    (regles + apprentissage)  ->  extraction + enrichissement + fiche tiers
    ->  controles  ->  doublons probables  ->  archivage Nextcloud  ->  index

Regles d'integrite :
  * le fichier d'origine est archive TEL QUEL ; son empreinte SHA-256 est
    calculee au depot, re-verifiee apres l'ecriture dans le stockage, puis a
    chaque telechargement ;
  * le fichier archive reste en lecture seule ; les corrections de metadonnees
    sont conservees dans l'historique du document ;
  * un doublon exact (meme SHA-256 pour le meme tenant) est refuse, un
    doublon probable (meme numero et meme emetteur, ou scan quasi identique)
    est signale et soumis a validation ;
  * toutes les requetes filtrent par tenant_id.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import mimetypes
import re
import threading
from datetime import date, timedelta
from math import isfinite
from pathlib import Path

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import SessionLocal
from ..envelope import AgentError
from ..models import (
    BusObject, ClassifierStat, Comment, Counter, DocSource, DocStatus, Document, ShareLink, Tenant,
    Workflow, utcnow,
)
from ..security import tenant_api_key
from . import learning, noyau_client
from .antivirus import scan_bytes
from .classifier import CATEGORIES, category_label, classify
from .extractor import extract_fields
from .isolation import extract_text_safely
from .ocr import OCRError, SUPPORTED_IMAGE_TYPES, detect_language, to_pdf_bytes
from .preprocess import hamming, perceptual_hash
from .splitter import detect_segments, split_pdf
from .storage import StorageError, get_storage, tenant_prefix
from .tenant_config import validate_config
from .text_utils import normalize, safe_filename

log = logging.getLogger("docvault.pipeline")

ALLOWED_TYPES = {"application/pdf"} | SUPPORTED_IMAGE_TYPES
EDITABLE_CATEGORIES = set(CATEGORIES)
LONG_RETENTION = {"facture", "devis_proforma", "bon_commande", "bon_livraison", "contrat", "fiche_paie", "releve_bancaire"}
NUMERIC_FIELDS = {"taux_tva", "droit_timbre", "loyer", "salaire", "capital_social", "remise", "net_a_payer",
                  "salaire_base", "salaire_brut", "irg", "primes", "solde_initial", "solde_final"}
_reference_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Outils
# ---------------------------------------------------------------------------

def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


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


def _archive_folder(doc: Document) -> str:
    folder = CATEGORIES.get(doc.category or "autre", CATEGORIES["autre"]).folder
    when = doc.doc_date or doc.created_at.date()
    return f"{tenant_prefix(doc.tenant_id)}/{folder}/{when.year:04d}/{when.month:02d}"


def compute_retention(doc: Document, config: dict) -> date:
    years = config["conservation_ans"] if doc.category in LONG_RETENTION else config["conservation_autres_ans"]
    base = doc.expiry_date if (doc.category == "contrat" and doc.expiry_date) else (
        doc.doc_date or (doc.archived_at or utcnow()).date())
    try:
        return base.replace(year=base.year + years)
    except ValueError:  # 29 fevrier
        return base.replace(year=base.year + years, day=28)


# ---------------------------------------------------------------------------
# Depot
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Traitement (execute par la file de traitement, voir jobs.py)
# ---------------------------------------------------------------------------

def process_document_job(tenant_id: str, document_id: str) -> None:
    """Point d'entree de la file de traitement : ouvre sa propre session."""
    with SessionLocal() as db:
        try:
            process_document(db, tenant_id, document_id)
        except AgentError:
            pass  # document supprime entre-temps


def _classify_with_learning(db: Session, tenant_id: str, text: str, filename: str):
    classification = classify(text, filename)
    learned = learning.predict(db, tenant_id, text)
    if learned is None:
        return classification
    category, probability = learned
    if category == classification.category:
        classification.confidence = round(min(0.99, max(classification.confidence, probability)), 2)
        classification.evidence = classification.evidence + ["confirme par vos validations precedentes"]
    elif probability >= 0.8 and classification.confidence < 0.75:
        classification.category = category
        classification.subcategory = None
        classification.confidence = round(probability * 0.9, 2)
        classification.evidence = ["appris de vos corrections precedentes"]
    return classification


def _probable_duplicate(db: Session, doc: Document) -> Document | None:
    base = select(Document).where(Document.tenant_id == doc.tenant_id, Document.id != doc.id,
                                  Document.superseded_by.is_(None))
    if doc.doc_number and doc.category in {"facture", "devis_proforma", "bon_commande", "bon_livraison"}:
        issuer = [Document.nif == doc.nif] if doc.nif else [Document.counterparty == doc.counterparty]
        if doc.nif or doc.counterparty:
            twin = db.execute(base.where(Document.doc_number == doc.doc_number, Document.category == doc.category,
                                         Document.source != DocSource.BUS.value,
                                         Document.id != (doc.parent_id or ""), *issuer)).scalars().first()
            if twin:
                return twin
    if doc.phash:
        # Scans quasi identiques, de meme categorie. Mesure : un meme document rescanne est a ~25 bits,
        # deux documents differents a >= 100 bits (sur 256) ; seuil fixe a 40.
        candidates = db.execute(base.where(Document.phash.is_not(None), Document.category == doc.category)
                                .order_by(Document.created_at.desc()).limit(3000)).scalars()
        for candidate in candidates:
            # Deux documents numerotes differemment ne sont jamais des doublons, meme si leur mise en
            # page est identique (toutes les factures d'un meme fournisseur partagent un modele).
            if doc.doc_number and candidate.doc_number and doc.doc_number != candidate.doc_number:
                continue
            if candidate.id != doc.parent_id and hamming(candidate.phash, doc.phash) <= 40:
                return candidate
    return None


def process_document(db: Session, tenant_id: str, document_id: str) -> Document:
    doc = get_document(db, tenant_id, document_id)
    tenant = db.get(Tenant, tenant_id)
    config = tenant_config(tenant)

    try:
        content = read_file(doc, verify=True)
        pdf_bytes = to_pdf_bytes(content, doc.mime_type)
        result = extract_text_safely(pdf_bytes, config["langues_ocr"])
    except (OCRError, StorageError, AgentError) as exc:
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
    if result.first_page_png:
        from PIL import Image

        doc.phash = perceptual_hash(Image.open(io.BytesIO(result.first_page_png)))

    classification = _classify_with_learning(db, tenant_id, result.text, doc.filename)
    doc.category = classification.category
    doc.subcategory = classification.subcategory
    doc.confidence = classification.confidence
    segments = detect_segments([p.text for p in result.pages]) if len(result.pages) > 1 else []
    doc.classification_details = {
        **classification.as_dict(), "avertissements": result.warnings, "scission": segments,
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

    twin = _probable_duplicate(db, doc)
    doc.duplicate_of = twin.id if twin else None

    _link_with_bus_invoice(db, doc)

    if doc.category == "facture" and doc.direction == "achat" and config["workflow_approbation"]:
        doc.workflow_status = Workflow.A_APPROUVER.value

    blocking = (doc.checks or {}).get("blocking") or []
    auto = (
        config["archivage_automatique"] and doc.category != "autre"
        and (doc.confidence or 0) >= config["seuil_confiance"]
        and not blocking and bool(result.text) and not segments and not doc.duplicate_of
    )
    doc.status = DocStatus.A_VALIDER.value
    db.commit()
    if auto:
        try:
            archive_document(db, doc, actor="systeme", validated_by="auto")
        except AgentError as exc:
            # Stockage indisponible (risque R5) : le document reste en attente, rien n'est perdu.
            db.rollback()
            doc = get_document(db, tenant_id, document_id)
            doc.error = f"Archivage differe : {exc.message}"
            db.commit()

    _post_processing_alerts(db, tenant, doc, config)
    return doc


def _link_with_bus_invoice(db: Session, doc: Document) -> None:
    """Rapproche une facture scannee de la facture recue du noyau portant le meme numero."""
    if doc.category != "facture" or not doc.doc_number:
        return
    twin = db.execute(select(Document).where(
        Document.tenant_id == doc.tenant_id, Document.source == DocSource.BUS.value,
        Document.doc_number == doc.doc_number, Document.id != doc.id,
    )).scalars().first()
    if twin is None:
        return
    doc.related_document_id = twin.id
    twin.related_document_id = doc.id
    statut = (twin.fields or {}).get("statut_paiement")
    if statut:
        doc.fields = {**doc.fields, "statut_paiement": statut}


def send_alert(db: Session, tenant: Tenant, doc: Document | None, event_type: str, severity: str, data: dict) -> None:
    noyau_client.send_event(tenant.id, tenant_api_key(tenant), event_type, severity, data)
    if doc is not None:  # memoire des alertes envoyees : une seule alerte par document et par type
        doc.alerts_sent = sorted(set(doc.alerts_sent or []) | {event_type})


def _post_processing_alerts(db: Session, tenant: Tenant, doc: Document, config: dict) -> None:
    if not config["alertes_actives"]:
        return
    alerts: list[tuple[str, str, dict]] = []
    base = {"document_id": doc.id, "reference": doc.reference, "categorie": doc.category}
    if doc.status == DocStatus.A_VALIDER.value:
        alerts.append(("document_a_valider", "info", base))
    if doc.duplicate_of:
        alerts.append(("doublon_probable", "low", base))
    checks = doc.checks or {}
    if doc.category == "facture" and checks.get("applicable") and (checks.get("missing") or checks.get("blocking")):
        alerts.append(("facture_non_conforme", "low", {**base, "mentions_manquantes": len(checks.get("missing") or []),
                                                       "incoherences": checks.get("blocking") or []}))
    if doc.expiry_date and doc.category == "contrat":
        days = (doc.expiry_date - date.today()).days
        if days < 0:
            alerts.append(("contrat_expire", "medium", {**base, "date_fin": doc.expiry_date.isoformat()}))
        elif days <= config["delai_alerte_contrat_jours"]:
            alerts.append(("contrat_expire_bientot", "medium",
                           {**base, "date_fin": doc.expiry_date.isoformat(), "jours_restants": days}))
    for event_type, severity, data in alerts:
        send_alert(db, tenant, doc, event_type, severity, data)
    if alerts:
        db.commit()


# ---------------------------------------------------------------------------
# Archivage
# ---------------------------------------------------------------------------

def _sidecar(doc: Document) -> bytes:
    """Fiche de metadonnees JSON deposee a cote du fichier (archive auto-descriptive)."""
    meta = {
        "reference": doc.reference, "document_id": doc.id, "fichier": doc.filename, "sha256": doc.sha256,
        "categorie": doc.category, "sous_categorie": doc.subcategory, "confiance": doc.confidence,
        "source": doc.source, "version": doc.version, "metadonnees": doc.fields, "etiquettes": doc.tags,
        "conformite": (doc.checks or {}).get("score"), "conserver_jusqu_au": str(doc.retention_until or ""),
        "archive_le": (doc.archived_at or utcnow()).isoformat() + "Z", "valide_par": doc.validated_by,
    }
    return json.dumps(meta, ensure_ascii=False, indent=2, default=str).encode("utf-8")


def archive_document(db: Session, doc: Document, actor: str, validated_by: str, commit: bool = True,
                     content: bytes | None = None) -> Document:
    if doc.is_archived:
        raise AgentError("Ce document est deja archive", 409)
    if doc.status == DocStatus.EN_TRAITEMENT.value and validated_by != "auto" and content is None:
        raise AgentError("Le document est encore en cours de traitement", 409)

    storage = get_storage()
    staging = staging_path(doc)
    if content is None:
        if not staging.exists():
            raise AgentError("Fichier introuvable dans la zone de traitement", 404)
        content = staging.read_bytes()
    if sha256(content) != doc.sha256:
        raise AgentError("Integrite compromise : le fichier ne correspond plus a son empreinte", 500)

    tenant = db.get(Tenant, doc.tenant_id)
    config = tenant_config(tenant)
    folder = _archive_folder(doc)
    version_suffix = f"_v{doc.version}" if (doc.version or 1) > 1 else ""
    path = f"{folder}/{doc.reference}{version_suffix}_{doc.filename}"
    try:
        storage.put(path, content, doc.mime_type)
        if sha256(storage.get(path)) != doc.sha256:  # relecture de controle
            raise AgentError("Integrite : le fichier relu dans l'archive differe de l'original", 502)
        ocr_tmp = staging.with_suffix(".ocr.pdf")
        if ocr_tmp.exists():
            doc.ocr_pdf_path = f"{folder}/{doc.reference}_ocr.pdf"
            storage.put(doc.ocr_pdf_path, ocr_tmp.read_bytes(), "application/pdf")
        doc.archived_at = utcnow()
        doc.validated_by = validated_by
        doc.retention_until = compute_retention(doc, config)
        storage.put(f"{folder}/{doc.reference}.metadata.json", _sidecar(doc), "application/json")
    except StorageError as exc:
        raise AgentError(f"Archivage impossible : {exc}", 502)

    doc.storage_backend = storage.name
    doc.storage_path = path
    doc.status = DocStatus.ARCHIVE.value
    doc.error = None

    if validated_by == "utilisateur" and doc.ocr_text:
        learning.learn(db, doc.tenant_id, doc.category, doc.ocr_text)
    if doc.parent_id:
        previous = db.execute(select(Document).where(
            Document.tenant_id == doc.tenant_id, Document.superseded_by.is_(None), Document.id != doc.id,
            or_(Document.id == doc.parent_id, Document.parent_id == doc.parent_id),
            Document.version < doc.version,
        )).scalars().all()
        for old in previous:
            old.superseded_by = doc.id
    if commit:
        db.commit()
    staging.unlink(missing_ok=True)
    staging.with_suffix(".ocr.pdf").unlink(missing_ok=True)
    return doc


def read_file(doc: Document, version: str = "original", verify: bool = True) -> bytes:
    if version == "ocr":
        if doc.ocr_pdf_path and doc.is_archived:
            try:
                return get_storage().get(doc.ocr_pdf_path)
            except StorageError as exc:
                raise AgentError(str(exc), 502)
        local = staging_path(doc).with_suffix(".ocr.pdf")
        if local.exists():
            return local.read_bytes()
        raise AgentError("Aucune version OCR cherchable pour ce document", 404)

    if doc.is_archived and doc.storage_path:
        try:
            content = get_storage().get(doc.storage_path)
        except StorageError as exc:
            raise AgentError(str(exc), 502)
    else:
        staging = staging_path(doc)
        if not staging.exists():
            raise AgentError("Fichier indisponible", 404)
        content = staging.read_bytes()
    if verify and sha256(content) != doc.sha256:
        raise AgentError("Integrite compromise : empreinte SHA-256 differente de celle enregistree", 500)
    return content


def verify_integrity(db: Session, doc: Document, actor: str) -> dict:
    try:
        content = read_file(doc, verify=False)
        actual = sha256(content)
        ok = actual == doc.sha256
        detail = "Empreinte conforme" if ok else "Empreinte differente : fichier altere"
    except AgentError as exc:
        ok, actual, detail = False, None, exc.message
    db.commit()
    return {"integre": ok, "sha256_attendu": doc.sha256, "sha256_calcule": actual, "detail": detail,
            "verifie_le": utcnow().isoformat() + "Z"}


# ---------------------------------------------------------------------------
# Corrections / validation humaine
# ---------------------------------------------------------------------------

def _coerce(key: str, value):
    if isinstance(value, str):
        value = value.strip()[:500]
    if value in ("", None):
        return None
    if (key.startswith("montant") and key != "montant_en_lettres") or key in NUMERIC_FIELDS:
        try:
            number = float(str(value).replace(" ", "").replace(" ", "").replace(",", "."))
            if isfinite(number):
                return number
        except ValueError:
            pass
        raise AgentError(f"Valeur numerique attendue pour '{key}'", 422)
    return value


def update_document(db: Session, doc: Document, actor: str, category: str | None = None,
                    fields: dict | None = None) -> Document:
    if doc.status == DocStatus.EN_TRAITEMENT.value:
        raise AgentError("Le document est encore en cours de traitement", 409)

    reclassify = bool(category and category != doc.category)
    current = dict(doc.fields or {})
    if reclassify:
        if doc.is_archived:
            raise AgentError("La categorie d'un document archive est verrouillee", 409)
        if category not in EDITABLE_CATEGORIES:
            raise AgentError("Categorie inconnue", 422)
        current = extract_fields(doc.ocr_text or "", category, doc.language)

    changes = {}
    for key, value in (fields or {}).items():
        key = str(key)[:48]
        if key.startswith("_") or key == "lignes":
            continue
        value = _coerce(key, value)
        if value is None:
            if key in current:
                changes[key] = {"avant": current.pop(key), "apres": None}
        elif current.get(key) != value:
            changes[key] = {"avant": current.get(key), "apres": value}
            current[key] = value
    if not changes and not reclassify:
        return doc

    # Reserve la version lue avant de publier la correction et son historique en une transaction.
    now = utcnow()
    claimed = db.execute(update(Document).where(
        Document.id == doc.id, Document.tenant_id == doc.tenant_id, Document.updated_at == doc.updated_at,
    ).values(updated_at=now).execution_options(synchronize_session=False))
    if claimed.rowcount != 1:
        raise AgentError("Le document a change. Actualisez la page avant de recommencer.", 409)

    if reclassify:
        doc.category = category
        doc.subcategory = None
        doc.confidence = 1.0
        doc.classification_details = {**(doc.classification_details or {}), "evidence": ["categorie choisie par l'utilisateur"]}
    doc.fields = current
    doc.updated_at = now
    if doc.is_archived:
        doc.metadata_history = [*(doc.metadata_history or []), {
            "date": now.isoformat(timespec="seconds") + "Z", "acteur": actor, "champs": changes,
        }]
    if doc.source != DocSource.BUS.value:
        if doc.category == "facture":
            config = tenant_config(db.get(Tenant, doc.tenant_id))
            doc.direction = invoice_direction(doc.fields, config)
        apply_checks(doc)
    refresh_index(doc)
    db.commit()
    return doc


def validate_and_archive(db: Session, doc: Document, actor: str) -> Document:
    if doc.status == DocStatus.ERREUR.value:
        raise AgentError("Document en erreur : relancez le traitement avant de l'archiver", 409)
    return archive_document(db, doc, actor=actor,
                            validated_by="noyau" if doc.source == DocSource.BUS.value else "utilisateur")


def delete_document(db: Session, doc: Document, actor: str) -> None:
    if doc.is_archived:
        raise AgentError("Un document archive ne peut pas etre supprime (voir la conservation legale)", 409)
    staging = staging_path(doc)
    staging.unlink(missing_ok=True)
    staging.with_suffix(".ocr.pdf").unlink(missing_ok=True)
    db.query(Comment).filter(Comment.document_id == doc.id, Comment.tenant_id == doc.tenant_id).delete()
    db.delete(doc)
    db.commit()


def reset_for_reprocess(db: Session, doc: Document, actor: str) -> Document:
    if doc.is_archived:
        raise AgentError("Document archive : lecture seule", 409)
    doc.status = DocStatus.EN_TRAITEMENT.value
    doc.error = None
    doc.processing_started_at = utcnow()
    db.commit()
    return doc


def create_version(db: Session, tenant: Tenant, doc: Document, filename: str, content: bytes,
                   declared_type: str | None, actor: str) -> Document:
    """Nouvelle version d'un document : l'ancienne reste archivee et est marquee "remplacee"."""
    if doc.superseded_by:
        raise AgentError("Une version plus recente existe deja : deposez la nouvelle version sur celle-ci", 409)
    new = ingest_upload(db, tenant, filename, content, declared_type, actor, source=DocSource.VERSION.value,
                        tags=doc.tags, parent=doc)
    return new


def split_document(db: Session, tenant: Tenant, doc: Document, actor: str) -> list[Document]:
    """Decoupe un PDF multi-documents selon les segments detectes ; l'original (non archive) est retire."""
    if doc.is_archived:
        raise AgentError("Un document archive ne peut pas etre decoupe", 409)
    segments = (doc.classification_details or {}).get("scission") or []
    if len(segments) < 2:
        raise AgentError("Aucun decoupage propose pour ce document", 409)
    pdf_bytes = to_pdf_bytes(read_file(doc), doc.mime_type)
    stem = doc.filename.rsplit(".", 1)[0]
    parts = []
    for index, (segment, data) in enumerate(zip(segments, split_pdf(pdf_bytes, segments)), start=1):
        name = f"{stem}_partie{index}_{segment['categorie']}.pdf"
        try:
            parts.append(ingest_upload(db, tenant, name, data, "application/pdf", actor,
                                       source=DocSource.SCISSION.value, tags=doc.tags))
        except AgentError as exc:
            if exc.status_code != 409:
                raise
    delete_document(db, doc, actor)
    return parts


# ---------------------------------------------------------------------------
# Purge (POST /tenant/deactivate)
# ---------------------------------------------------------------------------

def purge_tenant(db: Session, tenant: Tenant) -> dict:
    count = db.query(Document).filter(Document.tenant_id == tenant.id).count()
    storage_ok = True
    try:
        get_storage().delete_tree(tenant_prefix(tenant.id))
    except StorageError as exc:
        storage_ok = False
        log.error("Purge du stockage incomplete pour un tenant : %s", exc)
    staging = get_settings().staging_dir / tenant.id
    if staging.is_dir():
        for item in staging.iterdir():
            item.unlink(missing_ok=True)
        staging.rmdir()
    for model in (Comment, ShareLink, BusObject, ClassifierStat, Document, Counter):
        db.query(model).filter(model.tenant_id == tenant.id).delete(synchronize_session=False)
    db.delete(tenant)
    db.commit()
    return {"documents_supprimes": count, "stockage_purge": storage_ok}


def contracts_expiring(db: Session, tenant_id: str, days: int) -> list[Document]:
    limit = date.today() + timedelta(days=days)
    return list(db.execute(select(Document).where(
        Document.tenant_id == tenant_id, Document.category == "contrat", Document.superseded_by.is_(None),
        Document.expiry_date.is_not(None), Document.expiry_date <= limit,
    ).order_by(Document.expiry_date)).scalars())


def enrich_existing(db: Session, doc: Document) -> int:
    """
    Ajoute aux documents deja traites (ex. archives par la v1) les metadonnees que l'extracteur
    actuel sait produire. N'ajoute QUE des champs absents : aucune valeur existante ni aucun
    fichier n'est modifie (l'empreinte SHA-256 de l'archive reste inchangee). Retourne le nombre
    de champs ajoutes.
    """
    if not doc.ocr_text or not doc.category or doc.source == DocSource.BUS.value:
        return 0
    if doc.language is None:
        doc.language = detect_language(doc.ocr_text)
    fresh = extract_fields(doc.ocr_text, doc.category, doc.language)
    current = dict(doc.fields or {})
    added = [k for k in fresh if k not in current and fresh[k] not in (None, "", [])]
    if not added:
        return 0
    for key in added:
        current[key] = fresh[key]
    doc.fields = current
    if doc.category == "facture" and doc.direction is None:
        doc.direction = invoice_direction(current, tenant_config(db.get(Tenant, doc.tenant_id)))
    refresh_index(doc)
    if not doc.is_archived:
        apply_checks(doc)
    return len(added)
