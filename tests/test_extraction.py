"""Extraction des champs et des montants."""
from __future__ import annotations

import pytest

from app.services.amounts import amount_to_words_dzd, int_to_words_fr, parse_amount, words_match_amount
from app.services.classifier import classify
from app.services.extractor import extract_fields
from tests.conftest import CONTRACT_TEXT, INVOICE_TEXT


@pytest.mark.parametrize("text,expected", [
    (INVOICE_TEXT, "facture"),
    (CONTRACT_TEXT, "contrat"),
    ("FACTURE PROFORMA N PF-12\nTotal HT 10 000\nTVA 19% 1 900\nValidite de l'offre 30 jours", "devis_proforma"),
    ("DEVIS N D-2026-4\nOffre de prix valable 15 jours", "devis_proforma"),
    ("BON DE COMMANDE N BC-77\nQuantite commandee 10", "bon_commande"),
    ("BON DE LIVRAISON N BL-889\nQuantite livree 10\nRecu conforme", "bon_livraison"),
    ("BULLETIN DE PAIE\nSalaire de base 60 000\nIRG 4 500\nRetenue SS 5 400\nNet a payer 50 100", "fiche_paie"),
    ("RELEVE DE COMPTE\nBNA\nAncien solde 1 000\nNouveau solde 900", "releve_bancaire"),
    ("REPUBLIQUE ALGERIENNE DEMOCRATIQUE ET POPULAIRE\nATTESTATION DE MISE A JOUR\nCNAS", "document_administratif"),
    ("الجمهورية الجزائرية الديمقراطية الشعبية\nفاتورة رقم 15\nالمبلغ", "facture"),
    ("عقد عمل\nالطرف الأول\nالطرف الثاني", "contrat"),
    ("bonjour", "autre"),
])
def test_classification(text, expected):
    assert classify(text).category == expected


def test_contract_subtypes():
    assert classify(CONTRACT_TEXT).subcategory == "contrat_travail_cdd"
    bail = "CONTRAT DE BAIL\nEntre les soussignes le bailleur d'une part et le preneur d'autre part\nLoyer mensuel 80 000 DA"
    assert classify(bail).subcategory == "bail"


@pytest.mark.parametrize("raw,value", [
    ("1 234 567,89", 1234567.89), ("1.234.567,89", 1234567.89), ("1,234,567.89", 1234567.89),
    ("45000", 45000.0), ("45 000", 45000.0), ("1.500", 1500.0), ("12,5", 12.5), ("", None),
])
def test_parse_amount(raw, value):
    assert parse_amount(raw) == value


@pytest.mark.parametrize("n,words", [
    (1, "un"), (21, "vingt et un"), (71, "soixante et onze"), (80, "quatre-vingts"), (81, "quatre-vingt-un"),
    (99, "quatre-vingt-dix-neuf"), (100, "cent"), (200, "deux cents"), (201, "deux cent un"), (1000, "mille"),
    (200000, "deux cent mille"), (80000, "quatre-vingt mille"), (1000000, "un million"), (2500000, "deux millions cinq cent mille"),
])
def test_number_to_french_words(n, words):
    assert int_to_words_fr(n) == words


def test_amount_words_matching():
    assert amount_to_words_dzd(202300.5) == "deux cent deux mille trois cents dinars algeriens et cinquante centimes"
    assert words_match_amount("Deux cent deux mille trois cents dinars algériens", 202300)
    assert words_match_amount("deux-cent-deux-mille-trois-cent DA", 202300)
    assert not words_match_amount("deux cent mille dinars", 202300)
    assert words_match_amount("quarante-cinq mille soixante et onze dinars algeriens et vingt-cinq centimes", 45071.25)


def test_contract_fields_ignore_law_reference():
    f = extract_fields(CONTRACT_TEXT, "contrat")
    assert f["date_document"] == "2026-01-25"
    assert f["date_debut"] == "2026-02-01" and f["date_fin"] == "2027-01-31"
    assert f["partie_1"] == "SARL TECHNO SERVICES" and f["partie_2"] == "Monsieur BENALI Karim"
    assert f["salaire"] == 65000.0
    assert f.get("numero") != "90-11"
