"""
Metadonnees complementaires (au moins 5 par document exploitable).

1. Champs supplementaires propres a chaque categorie (adresses, remise,
   conditions de paiement, preavis, poste occupe, beneficiaire...).
2. Metadonnees derivees, communes a tous les documents :
     titre, langue, mots-cles, wilaya, periode (AAAA-MM), devise,
     references legales citees, nombre de dates / montants mentionnes.

La wilaya est deduite du code du registre du commerce (les deux premiers
chiffres du RC algerien designent la wilaya) ou, a defaut, du lieu cite
dans le document ("Fait a Blida", adresse...).
"""
from __future__ import annotations

import re
from collections import Counter

from .amounts import AMOUNT_PATTERN, parse_amount
from .text_utils import normalize, strip_accents

WILAYAS = {
    1: "Adrar", 2: "Chlef", 3: "Laghouat", 4: "Oum El Bouaghi", 5: "Batna", 6: "Bejaia", 7: "Biskra", 8: "Bechar",
    9: "Blida", 10: "Bouira", 11: "Tamanrasset", 12: "Tebessa", 13: "Tlemcen", 14: "Tiaret", 15: "Tizi Ouzou",
    16: "Alger", 17: "Djelfa", 18: "Jijel", 19: "Setif", 20: "Saida", 21: "Skikda", 22: "Sidi Bel Abbes",
    23: "Annaba", 24: "Guelma", 25: "Constantine", 26: "Medea", 27: "Mostaganem", 28: "M'Sila", 29: "Mascara",
    30: "Ouargla", 31: "Oran", 32: "El Bayadh", 33: "Illizi", 34: "Bordj Bou Arreridj", 35: "Boumerdes",
    36: "El Tarf", 37: "Tindouf", 38: "Tissemsilt", 39: "El Oued", 40: "Khenchela", 41: "Souk Ahras", 42: "Tipaza",
    43: "Mila", 44: "Ain Defla", 45: "Naama", 46: "Ain Temouchent", 47: "Ghardaia", 48: "Relizane",
    49: "Timimoun", 50: "Bordj Badji Mokhtar", 51: "Ouled Djellal", 52: "Beni Abbes", 53: "In Salah",
    54: "In Guezzam", 55: "Touggourt", 56: "Djanet", 57: "El M'Ghair", 58: "El Meniaa",
}
# Communes courantes rattachees a leur wilaya (adresses du Grand Alger notamment)
COMMUNES = {"bab ezzouar": "Alger", "hydra": "Alger", "el biar": "Alger", "kouba": "Alger", "cheraga": "Alger",
            "dely brahim": "Alger", "bir mourad rais": "Alger", "sidi m'hamed": "Alger", "rouiba": "Alger",
            "dar el beida": "Alger", "hussein dey": "Alger", "bab el oued": "Alger", "draria": "Alger",
            "es senia": "Oran", "bir el djir": "Oran", "el eulma": "Setif", "boufarik": "Blida"}

STOPWORDS = set("""
au aux avec ce ces cet cette dans de des du elle en et eux il ils je la le les leur leurs lui ma mais me meme mes moi
mon ne nos notre nous on ou par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un une vos votre vous
est sont ete etre avoir a ont fait faite sera seront ainsi lors entre dont tout tous toute toutes plus moins tres
article articles present presente presentes ci apres suit suivant suivante selon celle celui ceux leurs date
total montant numero page pages tel fax email adresse nom prenom monsieur madame societe sarl eurl spa ets
da dzd dinars dinar algeriens algerien ht ttc tva rc nif nis
""".split())

DOC_TITLES = re.compile(
    r"^\s*((?:facture|devis|bon\s+de\s+(?:commande|livraison)|contrat|convention|avenant|bail|bulletin\s+de\s+(?:paie|salaire)|"
    r"fiche\s+de\s+paie|releve\s+de\s+compte|attestation|certificat|proces[- ]verbal|decision|procuration|note\s+de\s+service|"
    r"فاتور|عقد|شهاد|محضر|كشف)[^\n]{0,80})$",
    re.IGNORECASE | re.MULTILINE,
)


def _first(pattern: str, text: str, group: int = 1, flags: int = re.IGNORECASE | re.MULTILINE) -> str | None:
    m = re.search(pattern, text, flags)
    return re.sub(r"\s+", " ", m.group(group)).strip(" :.,-\t") if m else None


def _amount(label: str, text: str) -> float | None:
    m = re.search(rf"(?:{label})[^\d\n]{{0,30}}{AMOUNT_PATTERN}(?![\d.,]*\s?%)", text, re.IGNORECASE)
    return parse_amount(m.group(m.lastindex)) if m else None


# ---------------------------------------------------------------------------
# Champs supplementaires par categorie
# ---------------------------------------------------------------------------

ADDRESS_HINT = r"(?:cite|rue|lot(?:issement)?|zone|z\.?i\b|bp\b|boulevard|bd\b|route|quartier|hai\b|avenue|cooperative|n\s*°\s*\d+)"


def extras_invoice(text: str) -> dict:
    f: dict = {}
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for line in lines[:12]:
        if re.search(ADDRESS_HINT, line, re.IGNORECASE) and not re.search(r"client|doit|nif|rc\b", line, re.I):
            f["adresse_emetteur"] = re.split(r"\s+-\s+t[eé]l|\s{2,}", line, flags=re.I)[0][:160]
            break
    for i, line in enumerate(lines):
        if re.match(r"(?:client|doit|destinataire|acheteur|facture\s+a)\b", line, re.I):
            for nxt in lines[i + 1:i + 3]:
                if re.search(ADDRESS_HINT, nxt, re.IGNORECASE) or re.search(r",\s*[A-Z][a-z]+$", nxt):
                    f["adresse_client"] = nxt[:160]
                    break
            break
    remise = _amount(r"remise|rabais|ristourne", text)
    if remise:
        f["remise"] = remise
    net = _amount(r"net\s+a\s+payer", text)
    if net:
        f["net_a_payer"] = net
    conditions = _first(r"(?:conditions?\s+de\s+(?:paiement|reglement)|paiement\s+a)\s*:?\s*([^\n]{3,60})", text)
    if conditions:
        f["conditions_paiement"] = conditions
    delivery = _first(r"date\s+de\s+livraison(?:\s+souhaitee)?\s*:?\s*(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})", text)
    if delivery:
        f["date_livraison"] = delivery
    validity = _first(r"validite(?:\s+de\s+l'?offre)?\s*:?\s*(\d+\s*jours?)", text)
    if validity:
        f["validite_offre"] = validity
    supplier = _first(r"fournisseur\s*:\s*([^\n]{3,80})", text)
    if supplier:
        f["fournisseur"] = supplier
    return f


def extras_contract(text: str) -> dict:
    f: dict = {}
    place = _first(r"fait\s+a\s+([A-Z][\w' -]{2,30}?)\s*,?\s*(?:le|en\s+date)", text)
    if place:
        f["lieu_signature"] = place
    copies = _first(r"en\s+(deux|trois|quatre|\d+)\s+exemplaires", text)
    if copies:
        f["nombre_exemplaires"] = {"deux": 2, "trois": 3, "quatre": 4}.get(copies.lower(), copies)
    notice = _first(r"preavis\s+(?:de\s+)?(\d+\s*(?:jours?|mois))", text)
    if notice:
        f["preavis"] = notice
    position = _first(r"en\s+qualite\s+de\s+([^\n.,]{3,60})", text)
    if position:
        f["poste"] = position
    workplace = _first(r"lieu\s+de\s+travail\s*:?\s*([^\n.,]{3,60})", text)
    if workplace:
        f["lieu_travail"] = workplace
    payment = _first(r"(?:payable|paye)\s+(d'avance|mensuellement|trimestriellement|annuellement|a\s+terme\s+echu)", text)
    if payment:
        f["modalite_paiement"] = payment
    return f


def extras_payslip(text: str) -> dict:
    f: dict = {}
    for label, key in [(r"salaire\s+brut|brut\s+imposable|total\s+brut", "salaire_brut"),
                       (r"prime(?:\s+de\s+\w+)?", "primes"), (r"cotisations?", "cotisations")]:
        value = _amount(label, text)
        if value:
            f[key] = value
    position = _first(r"(?:emploi|poste|fonction|qualification)\s*:\s*([^\n]{3,60})", text)
    if position:
        f["poste"] = position
    hired = _first(r"date\s+d'?(?:embauche|entree|recrutement)\s*:?\s*(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})", text)
    if hired:
        f["date_embauche"] = hired
    days = _first(r"(?:jours?\s+(?:travailles|ouvres)|nombre\s+de\s+jours)\s*:?\s*(\d{1,2})", text)
    if days:
        f["jours_travailles"] = int(days)
    ss = _first(r"n\s*°?\s*(?:de\s+)?(?:securite\s+sociale|ss|assure)\s*:?\s*(\d[\d ]{8,16})", text)
    if ss:
        f["numero_securite_sociale"] = ss.replace(" ", "")
    return f


def extras_bank(text: str) -> dict:
    f: dict = {}
    account = _first(r"(?:n\s*°?\s*de\s+compte|compte\s+n\s*°?)\s*:?\s*([\d ]{8,24})", text)
    if account:
        f["numero_compte"] = account.replace(" ", "")
    holder = _first(r"(?:titulaire|intitule\s+du\s+compte)\s*:?\s*([^\n]{3,60})", text)
    if holder:
        f["titulaire"] = holder
    period = re.search(r"du\s+(\d{1,2}/\d{1,2}/\d{2,4})\s+au\s+(\d{1,2}/\d{1,2}/\d{2,4})", text, re.I)
    if period:
        f["periode_releve"] = f"{period.group(1)} - {period.group(2)}"
    for label, key in [(r"total\s+(?:des\s+)?debits?", "total_debit"), (r"total\s+(?:des\s+)?credits?", "total_credit")]:
        value = _amount(label, text)
        if value:
            f[key] = value
    return f


def extras_admin(text: str) -> dict:
    f: dict = {}
    beneficiary = _first(r"(?:delivre[e]?\s+a|au\s+profit\s+de|nous\s+attestons\s+que(?:\s+l'(?:employeur|entreprise))?)\s+"
                         r"((?:la\s+|le\s+|l')?(?:SARL|EURL|SPA|ETS|M\.|Mme|Monsieur|Madame)?\s*[A-Z][^\n,]{2,60})", text)
    if beneficiary:
        f["beneficiaire"] = beneficiary
    place = _first(r"fait\s+a\s+([A-Z][\w' -]{2,30}?)\s*,?\s*le", text)
    if place:
        f["lieu"] = place
    signer = _first(r"^\s*(le\s+(?:directeur|chef|president|gerant|maire|wali|responsable)[^\n]{0,50})$", text)
    if signer:
        f["signataire"] = signer
    reg = _first(r"immatricule[e]?\s+sous\s+le\s+(?:numero|n\s*°)\s*(\d{6,15})", text)
    if reg:
        f["numero_immatriculation"] = reg
    return f


EXTRAS = {
    "facture": extras_invoice, "devis_proforma": extras_invoice, "bon_commande": extras_invoice,
    "bon_livraison": extras_invoice, "contrat": extras_contract, "fiche_paie": extras_payslip,
    "releve_bancaire": extras_bank, "document_administratif": extras_admin,
}


# ---------------------------------------------------------------------------
# Metadonnees derivees communes
# ---------------------------------------------------------------------------

def detect_title(text: str) -> str | None:
    m = DOC_TITLES.search(text[:1500])
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" :")[:90]
    for line in text.splitlines()[:8]:
        line = line.strip()
        if 6 <= len(line) <= 80 and line.upper() == line and any(c.isalpha() for c in line):
            return line[:90]
    return None


def keywords(text: str, limit: int = 6) -> list[str]:
    tokens = re.findall(r"[a-z]{4,}|[؀-ۿ]{3,}", normalize(text))
    counts = Counter(t for t in tokens if t not in STOPWORDS)
    return [word for word, _ in counts.most_common(limit)]


def wilaya_from_rc(rc: str | None) -> str | None:
    if not rc:
        return None
    m = re.match(r"(\d{2})", rc)
    return WILAYAS.get(int(m.group(1))) if m else None


def wilaya_from_text(text: str) -> str | None:
    flat = normalize(text[:2500])
    place = re.search(r"fait\s+a\s+([a-z' -]{3,30}?)\s*,?\s*le\b", flat)
    candidates = [place.group(1).strip()] if place else []
    candidates.append(flat)
    for zone in candidates:
        for commune, wilaya in COMMUNES.items():
            if re.search(rf"\b{re.escape(commune)}\b", zone):
                return wilaya
        for name in WILAYAS.values():
            if re.search(rf"\b{re.escape(normalize(name))}\b", zone):
                return name
    return None


def detect_currency(text: str) -> str | None:
    flat = strip_accents(text)
    if re.search(r"\b(?:EUR|euros?)\b|€", flat, re.I):
        return "EUR"
    if re.search(r"\b(?:USD|dollars?)\b|\$", flat, re.I):
        return "USD"
    if re.search(r"\b(?:DA|DZD|dinars?)\b|دج", flat, re.I):
        return "DZD"
    return None


def legal_references(raw_text: str) -> list[str]:
    refs = re.findall(
        r"\b((?:loi|ordonnance|decret(?:\s+executif)?)\s+n\s*[°o]?\.?\s*\d{2,4}\s*[-/]\s*\d{1,4})",
        strip_accents(raw_text), re.IGNORECASE)
    seen: list[str] = []
    for ref in refs:
        ref = re.sub(r"\s+", " ", ref).strip()
        if ref.lower() not in (s.lower() for s in seen):
            seen.append(ref)
    return seen[:10]


def derived_metadata(raw_text: str, fields: dict, language: str | None) -> dict:
    out: dict = {}
    title = detect_title(raw_text)
    if title:
        out["titre"] = title
    if language:
        out["langue"] = {"fr": "Francais", "en": "Anglais", "ar": "Arabe", "mixte": "Francais / arabe"}.get(language, language)
    words = keywords(raw_text)
    if words:
        out["mots_cles"] = ", ".join(words)
    wilaya = wilaya_from_rc(fields.get("rc_emetteur")) or wilaya_from_text(raw_text)
    if wilaya:
        out["wilaya"] = wilaya
    date_doc = fields.get("date_document")
    if date_doc:
        out["periode"] = str(date_doc)[:7]
    currency = detect_currency(raw_text)
    if currency:
        out["devise"] = currency
    refs = legal_references(raw_text)
    if refs:
        out["references_legales"] = "; ".join(refs)
    return out
