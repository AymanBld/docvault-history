"""
Generation d'une fiche d'archive PDF pour une facture recue du bus d'echange.

L'objet "facture" du registre INTER_AGENT_DATA_CONTRACT ne transporte pas
de fichier : l'agent produit donc un document PDF lisible et horodate qui
represente l'objet recu, afin que toute facture (scannee ou electronique)
soit archivee sous la meme forme dans Nextcloud.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pymupdf as fitz

from .amounts import amount_to_words_dzd, format_dzd

STATUTS_PAIEMENT = {
    "en_attente": "En attente de paiement",
    "payee": "Payee",
    "en_retard": "En retard de paiement",
    "annulee": "Annulee",
}


def build_invoice_sheet(external_id: str, version: int, payload: dict, tenant_id: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4
    blue = (0.09, 0.27, 0.55)
    grey = (0.35, 0.38, 0.43)

    page.draw_rect(fitz.Rect(0, 0, 595, 90), color=None, fill=blue)
    page.insert_text((40, 45), "DocVault", fontsize=22, fontname="hebo", color=(1, 1, 1))
    page.insert_text((40, 68), "Fiche d'archive - facture recue via le noyau de la plateforme",
                     fontsize=10, fontname="helv", color=(1, 1, 1))

    y = 130
    page.insert_text((40, y), f"FACTURE N {payload.get('numero_facture') or external_id}", fontsize=16, fontname="hebo")
    y += 30

    ttc = payload.get("montant_total_ttc")
    try:
        ttc_value = float(ttc) if ttc is not None else None
    except (TypeError, ValueError):
        ttc_value = None

    rows = [
        ("Identifiant (external_id)", external_id),
        ("Version de l'objet", str(version)),
        ("Reference commande", payload.get("reference_commande") or "-"),
        ("Montant total TTC", format_dzd(ttc_value)),
        ("Montant en lettres", amount_to_words_dzd(ttc_value) if ttc_value is not None else "-"),
        ("Statut du paiement", STATUTS_PAIEMENT.get(payload.get("statut_paiement"), payload.get("statut_paiement") or "-")),
    ]
    for key in ("client", "date_facture", "date_echeance"):
        value = payload.get(key)
        if isinstance(value, dict):
            value = value.get("nom") or ", ".join(f"{k}: {v}" for k, v in value.items())
        if value:
            rows.append((key.replace("_", " ").capitalize(), str(value)))

    for label, value in rows:
        page.draw_line((40, y + 8), (555, y + 8), color=(0.88, 0.9, 0.93), width=0.6)
        page.insert_text((40, y), label, fontsize=10, fontname="helv", color=grey)
        rect = fitz.Rect(230, y - 10, 555, y + 30)
        page.insert_textbox(rect, value, fontsize=10.5, fontname="helv")
        y += 30 if len(value) < 60 else 44

    stamp = datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    page.insert_text((40, 790), f"Archive le {stamp} - tenant {tenant_id[:8]}... - document genere par l'agent DocVault",
                     fontsize=8, fontname="helv", color=grey)
    page.insert_text((40, 805), "Source : objet 'facture' du bus d'echange (INTER_AGENT_DATA_CONTRACT).",
                     fontsize=8, fontname="helv", color=grey)

    doc.set_metadata({"title": f"Facture {external_id}", "author": "DocVault", "subject": "Fiche d'archive"})
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return data
