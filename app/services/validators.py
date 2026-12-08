"""
Controles de conformite et de coherence (WBS 6.4 - Validation).

Facture : mentions du decret executif n 05-468 du 10 decembre 2005 fixant
les conditions et modalites d'etablissement de la facture (vendeur :
denomination, adresse, forme juridique, RC, NIS, numero d'ordre, date,
designation, prix unitaire HT, total HT, taxes, total TTC en chiffres et
en lettres, mode de paiement ; acheteur : denomination, RC, NIS...).
Le NIF et l'article d'imposition sont controles comme mentions fiscales
recommandees.

Coherence arithmetique : HT + TVA (+ droit de timbre) = TTC, TVA = HT x
taux, taux dans {19 %, 9 %, 0 %} (taux en vigueur en Algerie), montant en
lettres conforme au montant en chiffres.

Contrat : parties, objet, date, signature ; pour un CDD, le terme doit
etre precise (loi 90-11 relative aux relations de travail, art. 12 : a
defaut, le contrat est repute a duree indeterminee).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from .amounts import amount_to_words_dzd, words_match_amount

OBLIGATOIRE = "obligatoire"
RECOMMANDE = "recommande"
COHERENCE = "coherence"

ALGERIAN_VAT_RATES = {19.0, 9.0, 0.0}


@dataclass
class Check:
    code: str
    label: str
    ok: bool
    level: str
    detail: str = ""


def _presence(fields: dict, key: str, label: str, level: str, ref: str = "") -> Check:
    value = fields.get(key)
    present = value not in (None, "", False)
    return Check(key, label, present, level, (str(value) if present and not isinstance(value, bool) else ref))


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1.0, 0.005 * max(abs(a), abs(b)))


def check_invoice(fields: dict) -> list[Check]:
    checks = [
        _presence(fields, "numero", "Numero d'ordre de la facture", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "date_document", "Date d'etablissement", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "emetteur", "Denomination / raison sociale du vendeur", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "forme_juridique", "Forme juridique du vendeur", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "rc_emetteur", "N du registre du commerce (RC) du vendeur", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "nis_emetteur", "N d'identification statistique (NIS) du vendeur", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "client", "Identification de l'acheteur", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "presence_designation", "Designation et quantite des biens/services", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "presence_prix_unitaire", "Prix unitaire hors taxes", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "montant_ht", "Prix total hors taxes", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "montant_ttc", "Prix total TTC (en chiffres)", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "montant_en_lettres", "Prix total TTC en lettres", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "mode_paiement", "Mode de paiement", OBLIGATOIRE, "Decret 05-468"),
        _presence(fields, "nif_emetteur", "NIF du vendeur", RECOMMANDE, "Mention fiscale"),
        _presence(fields, "article_imposition", "Article d'imposition", RECOMMANDE, "Mention fiscale"),
        _presence(fields, "nif_client", "NIF de l'acheteur (si professionnel)", RECOMMANDE, "Mention fiscale"),
        _presence(fields, "presence_cachet", "Cachet / signature du vendeur", RECOMMANDE, "Sauf facture teletransmise"),
    ]

    ht, tva, ttc = fields.get("montant_ht"), fields.get("montant_tva"), fields.get("montant_ttc")
    timbre = fields.get("droit_timbre") or 0.0
    rate = fields.get("taux_tva")

    if rate is not None:
        checks.append(Check("taux_tva_valide", "Taux de TVA en vigueur (19 % / 9 %)", float(rate) in ALGERIAN_VAT_RATES,
                            COHERENCE, f"{rate} %"))
    if ht is not None and ttc is not None:
        expected = ht + (tva or 0.0) + timbre
        checks.append(Check("total_coherent", "HT + TVA + timbre = TTC", _close(expected, ttc), COHERENCE,
                            f"{expected:,.2f} calcule / {ttc:,.2f} lu".replace(",", " ")))
    if ht is not None and tva is not None and rate:
        expected_tva = ht * float(rate) / 100
        checks.append(Check("tva_coherente", "TVA = HT x taux", _close(expected_tva, tva), COHERENCE,
                            f"{expected_tva:,.2f} attendu / {tva:,.2f} lu".replace(",", " ")))
    if ttc is not None and fields.get("montant_en_lettres"):
        match = words_match_amount(fields["montant_en_lettres"], ttc)
        checks.append(Check("lettres_coherentes", "Montant en lettres = montant en chiffres", match, COHERENCE,
                            "" if match else f"Attendu : {amount_to_words_dzd(ttc)}"))
    if (fields.get("mode_paiement") or "").startswith("espece"):
        checks.append(Check("timbre_especes", "Droit de timbre mentionne (paiement en especes)",
                            bool(fields.get("droit_timbre")), RECOMMANDE, "Paiement en especes : droit de timbre a verifier"))
    lines_total = fields.get("total_lignes_ht")
    if lines_total is not None and ht is not None:
        remise = fields.get("remise") or 0.0
        checks.append(Check("lignes_coherentes", "Somme des lignes = total HT", _close(lines_total - remise, ht)
                            or _close(lines_total, ht), COHERENCE,
                            f"{lines_total:,.2f} (lignes) / {ht:,.2f} (HT)".replace(",", " ")))
    nif = fields.get("nif_emetteur")
    if nif:
        checks.append(Check("nif_format", "Format du NIF (15 ou 20 chiffres)", len(nif) in (15, 20), COHERENCE, nif))
    return checks


def check_contract(fields: dict, subcategory: str | None) -> list[Check]:
    checks = [
        _presence(fields, "partie_1", "Premiere partie identifiee", OBLIGATOIRE),
        _presence(fields, "partie_2", "Seconde partie identifiee", OBLIGATOIRE),
        _presence(fields, "objet", "Objet du contrat", OBLIGATOIRE),
        _presence(fields, "date_document", "Date du contrat", OBLIGATOIRE),
        _presence(fields, "mention_signature", "Signatures / mention \"lu et approuve\"", OBLIGATOIRE),
        _presence(fields, "date_debut", "Date de prise d'effet", RECOMMANDE),
    ]
    is_cdd = (subcategory == "contrat_travail_cdd") or "CDD" in (fields.get("type_duree") or "")
    if is_cdd:
        has_term = bool(fields.get("date_fin") or fields.get("duree"))
        checks.append(Check("terme_cdd", "Terme ou duree du CDD precise", has_term, OBLIGATOIRE,
                            "Loi 90-11 art. 12 : a defaut, requalification en CDI"))
    if subcategory and subcategory.startswith("contrat_travail"):
        checks.append(_presence(fields, "salaire", "Remuneration", RECOMMANDE, "Loi 90-11"))
    if subcategory == "bail":
        checks.append(_presence(fields, "loyer", "Montant du loyer", OBLIGATOIRE))
        checks.append(_presence(fields, "duree", "Duree du bail", RECOMMANDE))
    return checks


def run_checks(category: str | None, subcategory: str | None, fields: dict) -> dict:
    if category == "facture":
        checks = check_invoice(fields)
    elif category == "contrat":
        checks = check_contract(fields, subcategory)
    else:
        return {"applicable": False, "score": None, "items": [], "blocking": []}

    mandatory = [c for c in checks if c.level == OBLIGATOIRE]
    score = round(sum(c.ok for c in mandatory) / len(mandatory), 2) if mandatory else None
    blocking = [c.code for c in checks if c.level == COHERENCE and not c.ok]
    return {
        "applicable": True,
        "score": score,
        "items": [asdict(c) for c in checks],
        "missing": [c.label for c in mandatory if not c.ok],
        "blocking": blocking,
    }
