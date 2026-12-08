"""
Bus d'echange du noyau (INTER_AGENT_DATA_CONTRACT).

Objets consommes :
  * facture     -> archivee (fiche PDF generee), versions et idempotence ;
  * commande    -> conservee en reference pour le rapprochement ;
  * expedition  -> conservee en reference pour le rapprochement.

Rapprochement "trois voies" d'une facture : commande (montant HT,
lignes) <-> expedition (statut de livraison) <-> facture (montant), via
`reference_commande`. Les champs inconnus sont ignores (regles communes).
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..envelope import AgentError
from ..models import BusObject, DocSource, DocStatus, Document, Tenant, utcnow
from .pdf_builder import build_invoice_sheet
from .pipeline import (
    _reference_lock, archive_document, next_reference, parse_date, refresh_index, sha256, staging_path,
)
from .text_utils import safe_filename

CONSUMED_TYPES = {"facture", "commande", "expedition"}
FACTURE_STATUTS = {"en_attente", "payee", "en_retard", "annulee"}


def ingest_bus_reference(db: Session, tenant: Tenant, object_type: str, external_id: str, version: int,
                         payload: dict) -> tuple[BusObject, str]:
    if not external_id:
        raise AgentError("external_id manquant", 422)
    obj = db.execute(select(BusObject).where(
        BusObject.tenant_id == tenant.id, BusObject.object_type == object_type, BusObject.external_id == external_id,
    )).scalar_one_or_none()
    if obj and obj.version >= version:
        return obj, "deja_a_jour"
    if obj is None:
        obj = BusObject(tenant_id=tenant.id, object_type=object_type, external_id=external_id)
        db.add(obj)
        action = "reception"
    else:
        action = "mise_a_jour"
    obj.version = version
    obj.payload = payload if isinstance(payload, dict) else {}
    obj.received_at = utcnow()
    db.flush()
    db.commit()
    return obj, action


def matching_for(db: Session, doc: Document) -> dict | None:
    """Rapprochement commande / expedition / facture pour une facture ayant une reference de commande."""
    if doc.category != "facture":
        return None
    ref = (doc.fields or {}).get("reference_commande")
    if not ref:
        return None
    objects = db.execute(select(BusObject).where(BusObject.tenant_id == doc.tenant_id)).scalars().all()
    commande = next((o for o in objects if o.object_type == "commande" and
                     (o.external_id == ref or o.payload.get("numero_commande") == ref)), None)
    expedition = next((o for o in objects if o.object_type == "expedition" and o.payload.get("reference_commande") == ref), None)
    result: dict = {"reference_commande": ref, "commande": None, "expedition": None, "ecarts": []}
    if commande:
        p = commande.payload
        result["commande"] = {"numero": p.get("numero_commande") or commande.external_id, "statut": p.get("statut"),
                              "montant_total_ht": p.get("montant_total_ht"), "client": (p.get("client") or {}).get("nom")
                              if isinstance(p.get("client"), dict) else p.get("client")}
        ht_commande, ht_facture = p.get("montant_total_ht"), (doc.fields or {}).get("montant_ht")
        if ht_commande is not None and ht_facture is not None and abs(float(ht_commande) - float(ht_facture)) > 1:
            result["ecarts"].append(f"Montant HT facture ({ht_facture}) different de la commande ({ht_commande})")
    else:
        result["ecarts"].append("Commande non recue sur le bus")
    if expedition:
        p = expedition.payload
        result["expedition"] = {"numero": p.get("numero_expedition") or expedition.external_id,
                                "statut": p.get("statut"), "transporteur": p.get("transporteur")}
        if p.get("statut") not in ("livree", None):
            result["ecarts"].append(f"Expedition non livree (statut : {p.get('statut')})")
    else:
        result["ecarts"].append("Expedition non recue sur le bus")
    result["concordant"] = not result["ecarts"]
    return result


def ingest_bus_invoice(db: Session, tenant: Tenant, external_id: str, version: int, payload: dict) -> tuple[Document, str]:
    """Archive (ou met a jour) une facture publiee sur le bus. Retourne (document, action)."""
    if not external_id:
        raise AgentError("external_id manquant", 422)
    payload = payload if isinstance(payload, dict) else {}
    numero = str(payload.get("numero_facture") or external_id)[:64]
    statut = payload.get("statut_paiement")
    if statut is not None and statut not in FACTURE_STATUTS:
        statut = None  # valeur inconnue ignoree silencieusement (regles communes du registre)

    try:
        ttc = float(payload["montant_total_ttc"]) if payload.get("montant_total_ttc") is not None else None
    except (TypeError, ValueError):
        ttc = None

    fields = {"numero": numero, "montant_ttc": ttc, "statut_paiement": statut,
              "reference_commande": payload.get("reference_commande"), "devise": "DZD",
              "titre": f"Facture {numero}", "source": "Bus d'echange du noyau"}
    client = payload.get("client")
    if isinstance(client, dict):
        client = client.get("nom")
    if client:
        fields["client"] = str(client)[:120]
    for key in ("date_facture", "date_echeance"):
        if parse_date(payload.get(key)):
            fields["date_document" if key == "date_facture" else key] = str(payload[key])[:10]
    if fields.get("date_document"):
        fields["periode"] = fields["date_document"][:7]
    fields = {k: v for k, v in fields.items() if v is not None}

    existing = db.execute(select(Document).where(
        Document.tenant_id == tenant.id, Document.source == DocSource.BUS.value, Document.external_ref == external_id,
    )).scalar_one_or_none()

    if existing and (existing.bus_version or 0) >= version:
        return existing, "deja_a_jour"  # idempotence : notification rejouee

    sheet = build_invoice_sheet(external_id, version, payload, tenant.id)

    with _reference_lock:
        if existing:
            doc = existing
            doc.fields = {**(doc.fields or {}), **fields}
            doc.bus_version = version
            doc.sha256 = sha256(sheet)
            doc.size_bytes = len(sheet)
            doc.status = DocStatus.EN_TRAITEMENT.value  # re-archivage de la nouvelle version
            doc.filename = safe_filename(f"facture_{numero}_v{version}.pdf")
            action = "mise_a_jour_bus"
        else:
            doc = Document(
                tenant_id=tenant.id, reference=next_reference(db, tenant.id),
                filename=safe_filename(f"facture_{numero}_v{version}.pdf"), mime_type="application/pdf",
                size_bytes=len(sheet), sha256=sha256(sheet), source=DocSource.BUS.value,
                external_ref=external_id, bus_version=version, status=DocStatus.EN_TRAITEMENT.value,
                category="facture", confidence=1.0, fields=fields, page_count=1, ocr_method="natif", language="fr",
                direction="vente", tags=[],
            )
            db.add(doc)
            action = "reception_bus"
        db.flush()

    doc.ocr_text = (
        f"Facture {numero}\nReference commande {fields.get('reference_commande', '-')}\n"
        f"Montant total TTC {ttc if ttc is not None else '-'} DA\nStatut paiement {statut or '-'}"
    )
    doc.classification_details = {"category": "facture", "confidence": 1.0, "evidence": ["objet facture du bus d'echange"]}
    doc.checks = {"applicable": False, "score": None, "items": [], "blocking": [],
                  "note": "Facture electronique transmise par le noyau (pas de controle des mentions papier)."}
    refresh_index(doc)
    try:
        archive_document(db, doc, actor="noyau", validated_by="noyau", commit=False, content=sheet)
    except AgentError as exc:
        # Le noyau ne renvoie pas une notification echouee : la facture est conservee
        # localement et pourra etre archivee des que le stockage sera de nouveau disponible.
        staging_path(doc).write_bytes(sheet)
        doc.status = DocStatus.A_VALIDER.value
        doc.error = f"Archivage differe : {exc.message}"
        action = "en_attente_archivage"

    # Rapprochement avec une facture scannee deja connue
    twin = db.execute(select(Document).where(
        Document.tenant_id == tenant.id, Document.source != DocSource.BUS.value,
        Document.category == "facture", Document.doc_number == numero,
    )).scalars().first()
    if twin is not None:
        doc.related_document_id = twin.id
        twin.related_document_id = doc.id
        if statut:
            twin.fields = {**(twin.fields or {}), "statut_paiement": statut}
    db.commit()
    return doc, action
