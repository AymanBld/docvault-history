"""
Recherche multicritere (WBS 5.4) : plein texte + metadonnees, toujours
restreinte au tenant appelant.

* Colonnes filtrees indexees (tenant + categorie / statut / date / numero /
  NIF) : reponse < 1 s (indicateur de la charte).
* Langage naturel : "factures de baraka en mars 2026" -> filtres (nlquery.py).
* Tolerance aux fautes : si aucun resultat, les mots sont rapproches du
  vocabulaire de l'entreprise (tiers, numeros, mots-cles) et la recherche
  est relancee avec la correction ("Vouliez-vous dire ...").
* Extraits : passage du texte OCR contenant les mots, surligne.
"""
from __future__ import annotations

import difflib
import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import DocSource, DocStatus, Document
from .amounts import format_dzd
from .classifier import CATEGORIES, category_label
from .nlquery import interpret, looks_natural
from .text_utils import normalize, strip_accents

SORTS = {
    "recent": Document.created_at.desc(),
    "ancien": Document.created_at.asc(),
    "date_doc": Document.doc_date.desc(),
    "montant": Document.amount_ttc.desc(),
    "reference": Document.reference.asc(),
}


@dataclass
class SearchQuery:
    q: str | None = None
    categorie: str | None = None
    statut: str | None = None
    source: str | None = None
    date_min: date | None = None
    date_max: date | None = None
    montant_min: float | None = None
    montant_max: float | None = None
    tiers: str | None = None
    nif: str | None = None
    numero: str | None = None
    sens: str | None = None           # achat | vente
    etiquette: str | None = None
    workflow: str | None = None
    doublons: bool = False
    expire: bool = False
    toutes_versions: bool = False
    tri: str = "recent"
    page: int = 1
    par_page: int = 20
    intelligent: bool = True
    interpretation: list[str] = field(default_factory=list)


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _apply_filters(stmt, query: SearchQuery, terms: list[str]):
    for term in terms[:8]:
        stmt = stmt.where(Document.search_text.like(f"%{_escape_like(term)}%", escape="\\"))
    if query.categorie:
        stmt = stmt.where(Document.category == query.categorie)
    if query.statut:
        stmt = stmt.where(Document.status == query.statut)
    if query.source:
        stmt = stmt.where(Document.source == query.source)
    if query.date_min:
        stmt = stmt.where(Document.doc_date >= query.date_min)
    if query.date_max:
        stmt = stmt.where(Document.doc_date <= query.date_max)
    if query.montant_min is not None:
        stmt = stmt.where(Document.amount_ttc >= query.montant_min)
    if query.montant_max is not None:
        stmt = stmt.where(Document.amount_ttc <= query.montant_max)
    if query.tiers:
        stmt = stmt.where(func.lower(Document.counterparty).like(f"%{_escape_like(query.tiers.lower())}%", escape="\\"))
    if query.nif:
        stmt = stmt.where(Document.nif == "".join(ch for ch in query.nif if ch.isdigit()))
    if query.numero:
        stmt = stmt.where(or_(
            func.lower(Document.doc_number).like(f"%{_escape_like(query.numero.lower())}%", escape="\\"),
            Document.reference == query.numero.upper(),
        ))
    if query.sens:
        stmt = stmt.where(Document.direction == query.sens)
    if query.etiquette:
        stmt = stmt.where(Document.search_text.like(f"%{_escape_like(normalize(query.etiquette))}%", escape="\\"))
    if query.workflow:
        stmt = stmt.where(Document.workflow_status == query.workflow)
    if query.doublons:
        stmt = stmt.where(Document.duplicate_of.is_not(None))
    if query.expire:
        stmt = stmt.where(Document.expiry_date.is_not(None), Document.expiry_date <= date.today() + timedelta(days=90))
    if not query.toutes_versions:
        stmt = stmt.where(Document.superseded_by.is_(None))
    return stmt


def _run(db: Session, tenant_id: str, query: SearchQuery, terms: list[str]) -> tuple[int, list[Document]]:
    stmt = _apply_filters(select(Document).where(Document.tenant_id == tenant_id), query, terms)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    per_page = max(1, min(query.par_page, 200))
    page = max(1, query.page)
    stmt = stmt.order_by(SORTS.get(query.tri, SORTS["recent"]), Document.id).offset((page - 1) * per_page).limit(per_page)
    return total, list(db.execute(stmt).scalars())


def vocabulary(db: Session, tenant_id: str) -> set[str]:
    rows = db.execute(select(Document.counterparty, Document.doc_number, Document.filename, Document.fields)
                      .where(Document.tenant_id == tenant_id).limit(5000)).all()
    words: set[str] = set()
    for counterparty, number, filename, fields in rows:
        source = " ".join(filter(None, [counterparty, number, filename.replace("_", " "),
                                        str((fields or {}).get("mots_cles", "")), str((fields or {}).get("titre", ""))]))
        words.update(w for w in re.findall(r"[a-z0-9؀-ۿ-]{3,}", normalize(source)))
    return words


def search_documents(db: Session, tenant_id: str, query: SearchQuery) -> dict:
    if query.q and query.intelligent and looks_natural(query.q):
        meaning = interpret(query.q)
        for key, value in meaning.filters.items():
            if getattr(query, key, None) in (None, False, ""):
                setattr(query, key, value)
        query.interpretation = meaning.labels
        query.q = meaning.text or None

    terms = normalize(query.q).split() if query.q else []
    total, items = _run(db, tenant_id, query, terms)
    suggestion = None
    if total == 0 and terms:
        vocab = vocabulary(db, tenant_id)
        corrected = []
        for term in terms:
            match = difflib.get_close_matches(term, vocab, n=1, cutoff=0.72) if term not in vocab else [term]
            corrected.append(match[0] if match else term)
        if corrected != terms:
            total, items = _run(db, tenant_id, query, corrected)
            suggestion = " ".join(corrected) if total else None
    per_page = max(1, min(query.par_page, 200))
    return {"items": items, "total": total, "page": max(1, query.page), "par_page": per_page,
            "pages": max(1, -(-total // per_page)), "suggestion": suggestion,
            "interpretation": query.interpretation, "termes": terms if suggestion is None else suggestion.split()}


def snippet(text: str | None, terms: list[str], width: int = 180) -> str | None:
    """Extrait HTML (echappe) du texte autour du premier terme trouve, termes surlignes par <mark>."""
    if not text or not terms:
        return None
    # Texte "aplati" de meme longueur que l'original pour retrouver les positions.
    flat = "".join((strip_accents(ch).lower() or " ")[0] for ch in text)
    positions = [flat.find(t) for t in terms if t and flat.find(t) >= 0]
    if not positions:
        return None
    start = max(0, min(positions) - width // 3)
    end = min(len(text), start + width)
    segment, flat_segment = text[start:end], flat[start:end]
    spans = []
    for term in terms:
        for m in re.finditer(re.escape(term), flat_segment):
            spans.append((m.start(), m.end()))
    spans.sort()
    out, cursor = [], 0
    for a, b in spans:
        if a < cursor:
            continue
        out.append(html.escape(segment[cursor:a]))
        out.append(f"<mark>{html.escape(segment[a:b])}</mark>")
        cursor = b
    out.append(html.escape(segment[cursor:]))
    prefix = "… " if start > 0 else ""
    suffix = " …" if end < len(text) else ""
    return prefix + re.sub(r"\s+", " ", "".join(out)).strip() + suffix


def statistics(db: Session, tenant_id: str) -> dict:
    base = (Document.tenant_id == tenant_id, Document.superseded_by.is_(None))
    by_category = dict(db.execute(select(Document.category, func.count()).where(*base).group_by(Document.category)).all())
    by_status = dict(db.execute(select(Document.status, func.count()).where(*base).group_by(Document.status)).all())
    total_bytes = db.execute(select(func.coalesce(func.sum(Document.size_bytes), 0)).where(Document.tenant_id == tenant_id)).scalar_one()
    from_bus = db.execute(select(func.count()).where(*base, Document.source == DocSource.BUS.value)).scalar_one()
    duplicates = db.execute(select(func.count()).where(*base, Document.duplicate_of.is_not(None))).scalar_one()
    avg_conf = db.execute(select(func.avg(Document.confidence)).where(*base, Document.confidence.is_not(None))).scalar_one()
    return {
        "total": sum(by_status.values()),
        "par_categorie": {code: by_category.get(code, 0) for code in CATEGORIES if by_category.get(code)},
        "par_statut": {s.value: by_status.get(s.value, 0) for s in DocStatus},
        "volume_octets": int(total_bytes or 0),
        "recus_du_bus": int(from_bus),
        "doublons_probables": int(duplicates),
        "confiance_moyenne": round(float(avg_conf), 2) if avg_conf is not None else None,
    }



# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------

def document_summary(doc: Document) -> dict:
    return {
        "id": doc.id, "reference": doc.reference, "fichier": doc.filename, "categorie": doc.category,
        "categorie_libelle": category_label(doc.category) if doc.category else None,
        "sous_categorie": doc.subcategory, "confiance": doc.confidence, "statut": doc.status, "source": doc.source,
        "numero": doc.doc_number, "date_document": doc.doc_date, "tiers": doc.counterparty,
        "montant": float(doc.amount_ttc) if doc.amount_ttc is not None else None,
        "montant_affiche": format_dzd(float(doc.amount_ttc)) if doc.amount_ttc is not None else None,
        "date_fin": doc.expiry_date, "sens": doc.direction,
        "conformite": (doc.checks or {}).get("score"), "taille": doc.size_bytes, "pages": doc.page_count,
        "etiquettes": doc.tags or [], "circuit": doc.workflow_status,
        "version": doc.version, "remplace_par": doc.superseded_by, "doublon_probable_de": doc.duplicate_of,
        "metadonnees_nombre": len([k for k in (doc.fields or {}) if not k.startswith("presence")]),
        "cree_le": doc.created_at, "archive_le": doc.archived_at,
    }


def document_detail(doc: Document) -> dict:
    data = document_summary(doc)
    data.update({
        "type_mime": doc.mime_type, "sha256": doc.sha256, "langue": doc.language,
        "metadonnees": doc.fields or {}, "controles": doc.checks or {},
        "historique_metadonnees": doc.metadata_history or [],
        "classification": doc.classification_details or {},
        "ocr": {"methode": doc.ocr_method, "confiance": doc.ocr_confidence, "langues": doc.ocr_langs,
                "texte": doc.ocr_text, "version_cherchable": bool(doc.ocr_pdf_path)},
        "archive": {"stockage": doc.storage_backend, "chemin": doc.storage_path, "valide_par": doc.validated_by,
                    "conserver_jusqu_au": doc.retention_until, "gel_juridique": doc.legal_hold},
        "external_id": doc.external_ref, "version_bus": doc.bus_version, "document_lie": doc.related_document_id,
        "document_parent": doc.parent_id, "erreur": doc.error,
    })
    return data
