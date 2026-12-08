"""Classement des factures et contrats scannes (francais / anglais), y compris de mauvaise qualite.

Cause du probleme "mes factures et contrats finissent dans Autre document" :
  * aucun mot-cle anglais (invoice, agreement...) : un contrat anglais parfaitement lu tombait dans "autre" ;
  * l'arabe active par defaut sur une page latine : sur un scan pale, Tesseract inventait des caracteres arabes ;
  * scans pales / photos / pages couchees mal pretraites ;
  * le seuil minimal renvoyait vers "autre" des que l'OCR abimait un mot-titre ;
  * une couche texte parasite ("Scanned with ...") etait crue a la place de l'OCR.
"""
from __future__ import annotations

import pymupdf as fitz
import pytest

from app.services.classifier import WEAK_CONFIDENCE_CAP, classify, repair_ocr_text
from app.services.ocr import (
    _langs_for_page, detect_language, native_text_quality, split_langs, to_pdf_bytes,
)
from tests.conftest import (
    CONTRACT_EN_TEXT, CONTRACT_TEXT, INVOICE_EN_TEXT, INVOICE_TEXT, make_degraded_scan, make_text_pdf,
)

# ------------------------------------------------------------- classifieur seul


@pytest.mark.parametrize("text,expected", [
    (INVOICE_EN_TEXT, "facture"),
    (CONTRACT_EN_TEXT, "contrat"),
    ("TAX INVOICE\nInvoice number: 2026/15\nBalance due: 12 000 DZD", "facture"),
    ("EMPLOYMENT CONTRACT\nThe employer and the employee agree on a fixed-term contract.", "contrat"),
    ("LEASE AGREEMENT\nThe landlord leases the premises to the tenant. Monthly rent: 80 000 DA", "contrat"),
    ("QUOTATION No. Q-77\nValid for 30 days\nSubtotal 10 000", "devis_proforma"),
    ("PURCHASE ORDER\nPO number: 4471", "bon_commande"),
    ("DELIVERY NOTE\nGoods received by: K. Benali", "bon_livraison"),
    ("PAYSLIP - March 2026\nBasic salary 60 000\nNet pay 50 100", "fiche_paie"),
    ("BANK STATEMENT\nOpening balance 1 000\nClosing balance 900", "releve_bancaire"),
])
def test_english_documents_are_classified(text, expected):
    assert classify(text).category == expected


@pytest.mark.parametrize("text,expected", [
    ("F A C T U R E N° 12\nTotal TTC : 11 900,00 DA", "facture"),          # lettres espacees
    ("C0NTRAT DE TRAVA1L\nEntre les soussignes", "contrat"),               # 0 / 1 lus a la place de O / I
    ("FACTUER N° FA-12\nTVA 19 %\nTotal TTC 1 190", "facture"),            # inversion de lettres
    ("lNVOlCE No. 15\nSubtotal 100\nVAT 19 %", "facture"),                  # l pour I
    ("AGREEMNT\nThe parties agree as follows", "contrat"),                  # lettre manquante
    ("Contrat de presta-\ntion de services\nArticle 1 : Objet", "contrat"),  # mot coupe en fin de ligne
])
def test_ocr_errors_do_not_send_documents_to_other(text, expected):
    result = classify(text)
    assert result.category == expected, result.scores


def test_repair_keeps_numbers_intact():
    assert "inv-2026-0087" in repair_ocr_text("INV-2026-0087")
    assert "facture" in repair_ocr_text("F A C T U R E")


def test_other_is_a_last_resort():
    # Aucun indice : "autre"
    assert classify("bonjour, ceci est une note").category == "autre"
    assert classify("").category == "autre"
    # Indice faible mais reel : la categorie est proposee avec une confiance basse (validation humaine)
    weak = classify("Montant HT 1 000 DA")
    assert weak.category == "facture" and weak.confidence <= WEAK_CONFIDENCE_CAP
    # Indice net : confiance elevee
    assert classify(INVOICE_TEXT).confidence >= 0.9 and classify(CONTRACT_EN_TEXT).confidence >= 0.9


def test_french_documents_still_classified():
    assert classify(INVOICE_TEXT).category == "facture"
    assert classify(CONTRACT_TEXT).category == "contrat"
    assert classify(CONTRACT_TEXT).subcategory == "contrat_travail_cdd"
    assert classify(CONTRACT_EN_TEXT).subcategory == "contrat_prestation"


# ---------------------------------------------------------------- OCR : unitaire


def test_script_routing_avoids_arabic_on_latin_pages():
    assert split_langs("fra+eng+ara") == ("fra+eng", "ara+fra+eng")
    assert split_langs("fra+eng") == ("fra+eng", None)
    assert _langs_for_page({"script": "Latin", "script_conf": 9.0}, "fra+eng+ara") == ("fra+eng", "ara+fra+eng")
    assert _langs_for_page({"script": "Arabic", "script_conf": 4.0}, "fra+eng+ara") == ("ara+fra+eng", "fra+eng")
    assert _langs_for_page({}, "fra+eng+ara")[0] == "fra+eng"


def test_language_detection_knows_english():
    assert detect_language(CONTRACT_EN_TEXT) == "en"
    assert detect_language(CONTRACT_TEXT) == "fr"


def test_native_text_quality():
    assert native_text_quality("Facture numero 12 du 3 mars") > 0.6
    assert native_text_quality("%$# @@ ¤¤ 0x1f ##") < 0.4


def test_small_photo_is_scaled_to_a4_page():
    from PIL import Image
    import io

    buf = io.BytesIO()
    Image.new("RGB", (1100, 1550), "white").save(buf, "JPEG")
    pdf = fitz.open(stream=to_pdf_bytes(buf.getvalue(), "image/jpeg"), filetype="pdf")
    assert abs(pdf[0].rect.width - 595) < 2  # largeur A4 : le rendu a 300 dpi agrandit la photo


# --------------------------------------------------- chaine complete (Tesseract)


@pytest.mark.parametrize("text,kind,expected", [
    (INVOICE_TEXT, "pale", "facture"),
    (CONTRACT_TEXT, "pale", "contrat"),
    (INVOICE_EN_TEXT, "photo", "facture"),
    (CONTRACT_EN_TEXT, "photo", "contrat"),
    (INVOICE_EN_TEXT, "rot90", "facture"),
    (CONTRACT_TEXT, "rot90", "contrat"),
    (INVOICE_TEXT, "junk_layer", "facture"),
    (CONTRACT_EN_TEXT, "junk_layer", "contrat"),
])
def test_degraded_scans_are_classified(tenant, text, kind, expected):
    content, mime = make_degraded_scan(text, kind)
    name = "scan.jpg" if mime == "image/jpeg" else "scan.pdf"
    r = tenant.upload(name, content, mime)
    assert r.status_code == 200, r.text
    doc = tenant.get(r.json()["data"]["acceptes"][0]["id"])
    assert doc["categorie"] == expected, (kind, doc["categorie"], doc["ocr"])
    assert doc["ocr"]["methode"] == "ocr"
    assert doc["ocr"]["confiance"] >= 60, doc["ocr"]


def test_native_english_invoice_is_archived(tenant):
    doc = tenant.get(tenant.upload("inv.pdf", make_text_pdf(INVOICE_EN_TEXT)).json()["data"]["acceptes"][0]["id"])
    assert doc["categorie"] == "facture" and doc["langue"] == "en"
