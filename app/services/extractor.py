"""
Extraction des metadonnees (WBS 6.3) a partir du texte OCR.

Identifiants et mentions propres aux documents d'entreprise algeriens :
  * NIF  - Numero d'Identification Fiscale (DGI), 15 ou 20 chiffres ;
  * NIS  - Numero d'Identification Statistique (ONS), 15 chiffres ;
  * RC   - Registre du Commerce (CNRC), ex. "16/00-0123456 B 19" ;
  * AI   - Article d'Imposition, 11 chiffres ;
  * RIB  - 20 chiffres ;
  * montants en DA / DZD (HT, TVA 19 % ou 9 %, droit de timbre, TTC),
    montant en lettres ("Arretee la presente facture a la somme de ...").

Les champs extraits sont des PROPOSITIONS : l'utilisateur les valide ou
les corrige dans l'interface avant l'archivage definitif.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .amounts import AMOUNT_PATTERN, parse_amount
from .text_utils import strip_accents

FLAGS = re.IGNORECASE | re.MULTILINE

MONTHS = {
    "janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7,
    "aout": 8, "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12,
}
DATE_NUM = r"(\d{1,2})\s?[/\-.]\s?(\d{1,2})\s?[/\-.]\s?(\d{4}|\d{2})"
DATE_TXT = r"(\d{1,2})(?:er)?\s+(" + "|".join(MONTHS) + r")\s+(\d{4})"
DATE_ISO = r"(\d{4})-(\d{2})-(\d{2})"
ANY_DATE = rf"(?:{DATE_NUM}|{DATE_TXT}|{DATE_ISO})"

# Entre un libelle et sa valeur : du texte, eventuellement un pourcentage ("TVA 19 % :"), au plus un saut de ligne.
_GAP_UNIT = r"(?:[^\d\n]|\d{1,2}(?:[.,]\d+)?\s?%)"
GAP = rf"{_GAP_UNIT}{{0,40}}?(?:\n{_GAP_UNIT}{{0,25}}?)?"
NOT_PERCENT = r"(?![\d.,]*\s?%)"
LEGAL_FORM_CODES = r"\b(SARL|EURL|SPA|S\.P\.A|SNC|SCS|SCA|EPE|EPIC|ETS|GIE)\b"
LEGAL_FORMS = r"\b(SARL|EURL|SPA|S\.P\.A|SNC|SCS|SCA|EPE|EPIC|ETS|Ets|GIE|Entreprise|Societe|Groupe|Laboratoire|Cabinet|Bureau)\b"


# ---------------------------------------------------------------------------
# Outils
# ---------------------------------------------------------------------------

def _to_date(groups: tuple) -> date | None:
    d1, m1, y1, d2, m2, y2, y3, m3, d3 = groups
    try:
        if d1:
            year = int(y1)
            year += 2000 if year < 100 else 0
            return date(year, int(m1), int(d1))
        if d2:
            return date(int(y2), MONTHS[m2.lower()], int(d2))
        if y3:
            return date(int(y3), int(m3), int(d3))
    except (ValueError, KeyError):
        return None
    return None


def find_dates(text: str) -> list[date]:
    found = []
    for m in re.finditer(ANY_DATE, text, FLAGS):
        d = _to_date(m.groups())
        if d and 1990 <= d.year <= 2100:
            found.append(d)
    return found


def _date_after(labels: str | list[str], text: str) -> date | None:
    """Premiere date suivant un libelle ; les libelles sont essayes par ordre de priorite."""
    for label in ([labels] if isinstance(labels, str) else labels):
        for m in re.finditer(rf"(?:{label})\s*[:\-]?\s*{ANY_DATE}", text, FLAGS):
            d = _to_date(m.groups()[-9:])
            if d and 1990 <= d.year <= 2100:
                return d
    return None


def _amount_after(label: str, text: str, last: bool = False) -> float | None:
    matches = list(re.finditer(rf"(?:{label}){GAP}{AMOUNT_PATTERN}{NOT_PERCENT}", text, FLAGS))
    if not matches:
        return None
    m = matches[-1] if last else matches[0]
    return parse_amount(m.group(m.lastindex))


def _first(pattern: str, text: str, group: int = 1) -> str | None:
    m = re.search(pattern, text, FLAGS)
    return m.group(group).strip(" :.-\t") if m else None


def _digits(value: str | None) -> str | None:
    return re.sub(r"\D", "", value) if value else None


def _ids(label: str, text: str, min_len: int, max_len: int) -> list[str]:
    """Tous les identifiants numeriques apres un libelle (vendeur puis client)."""
    out: list[str] = []
    for m in re.finditer(rf"{label}\s*(?:n\s*[°o]?\.?)?\s*[:.\-]?\s*((?:\d[ .]?){{{min_len},{max_len}}})", text, FLAGS):
        digits = _digits(m.group(1))
        if digits and min_len <= len(digits) <= max_len and digits not in out:
            out.append(digits)
    return out


def _clean_party(value: str | None) -> str | None:
    if not value:
        return None
    value = re.split(r"\s{2,}|\b(?:NIF|NIS|RC|Adresse|Tel|Tél|Fax|Email)\b", value, maxsplit=1, flags=re.I)[0]
    value = re.split(
        r",\s*(?:ci-?apres|represente|ne\s+le|nee\s+le|sise?\b|domicilie|demeurant|d'?\s*une\s+part|d'?\s*autre\s+part|agissant)",
        value, maxsplit=1, flags=re.I,
    )[0]
    value = re.sub(r"^(?:et|entre)\s+", "", value.strip(), flags=re.I)
    value = value.strip(" :,.-\t")
    return value[:120] if len(value) >= 3 else None


# ---------------------------------------------------------------------------
# Extraction commune
# ---------------------------------------------------------------------------

def extract_common(text: str) -> dict:
    fields: dict = {}
    nifs = _ids(r"(?:\bN\.?\s?I\.?\s?F\.?|رقم\s+التعريف\s+الجبائي)", text, 15, 20)
    niss = _ids(r"(?:\bN\.?\s?I\.?\s?S\.?|رقم\s+التعريف\s+الإحصائي)", text, 15, 15)
    ais = _ids(r"(?:\bA\.?\s?I\.?\b|Art(?:icle)?\.?\s*(?:d'?\s*)?imp(?:osition)?\.?)", text, 11, 11)
    rcs = []
    for m in re.finditer(
        r"(?:\bR\.?\s?C\.?|Registre\s+(?:du|de)\s+commerce|السجل\s+التجاري)\s*(?:n\s*[°o]?\.?|رقم)?\s*[:.\-]?\s*"
        r"(\d{2}\s?/\s?\d{2}\s?-\s?\d{5,8}\s?[A-Z]\s?\d{2}|\d{2}\s?[A-Z]\s?\d{5,8}(?:\s?-\s?\d{2}/\d{2})?)",
        text, FLAGS,
    ):
        value = re.sub(r"\s+", "", m.group(1)).upper()
        if value not in rcs:
            rcs.append(value)
    rib = _ids(r"\b(?:RIB|R\.I\.B|Compte\s+bancaire)", text, 20, 20)

    if nifs:
        fields["nif_emetteur"] = nifs[0]
        if len(nifs) > 1:
            fields["nif_client"] = nifs[1]
    if niss:
        fields["nis_emetteur"] = niss[0]
        if len(niss) > 1:
            fields["nis_client"] = niss[1]
    if rcs:
        fields["rc_emetteur"] = rcs[0]
        if len(rcs) > 1:
            fields["rc_client"] = rcs[1]
    if ais:
        fields["article_imposition"] = ais[0]
    if rib:
        fields["rib"] = rib[0]

    email = _first(r"([\w.+-]+@[\w-]+\.[\w.]{2,})", text)
    if email:
        fields["email"] = email.lower()
    phone = _first(r"(?:t[eé]l(?:[eé]phone)?|mobile|portable|fax|هاتف)\.?\s*(?:/\s*fax)?\s*:?\s*((?:\+213|00213|0)\s?[2-7](?:[\s.]?\d){7,8})", text)
    if phone:
        fields["telephone"] = re.sub(r"[\s.]", "", phone)

    form = _first(LEGAL_FORM_CODES, text)
    if form:
        fields["forme_juridique"] = form.upper().replace(".", "")
    capital = _amount_after(r"capital\s+(?:social\s+)?(?:de\s+)?", text)
    if capital:
        fields["capital_social"] = capital

    doc_date = _date_after([
        r"fait\s+a\s+[\w' -]{2,30}?,?\s*(?:le|en\s+date\s+du)",
        r"date\s+(?:de\s+(?:la\s+)?facture|d'?emission|du\s+document|d'?etablissement)",
        r"\bdate\b",
        r"^[A-Z][\w' -]{2,30},\s*le",
        r"\ble\b",
    ], text)
    if not doc_date:
        dates = find_dates(text)
        doc_date = dates[0] if dates else None
    if doc_date:
        fields["date_document"] = doc_date.isoformat()

    issuer = _first(r"(?:raison\s+sociale|fournisseur|vendeur|emetteur)\s*:\s*(.+)", text)
    if not issuer:
        for line in text.splitlines()[:15]:
            m = re.search(LEGAL_FORMS, line)
            if (m and m.start() <= 25 and len(line) <= 90
                    and not re.search(r"client|doit|destinataire|acheteur|nous\s+|atteste", line, re.I)):
                issuer = line
                break
    issuer = _clean_party(issuer)
    if issuer:
        fields["emetteur"] = issuer
    return fields


# ---------------------------------------------------------------------------
# Extraction specifique par categorie
# ---------------------------------------------------------------------------

def _payment_mode(text: str) -> str | None:
    zone = _first(r"(?:mode|condition)s?\s+de\s+(?:paiement|reglement)\s*:?\s*(.{0,60})", text) or text
    m = re.search(r"\b(especes|espece|cheque|virement|versement|traite|carte\s+cib|cib|edahabia|a\s+terme|credit)\b", zone, re.I)
    if not m:
        return None
    value = m.group(1).lower()
    return {"espece": "especes", "cib": "carte CIB", "carte cib": "carte CIB"}.get(value, value)


def extract_invoice(text: str) -> dict:
    f: dict = {}
    number = _first(
        r"facture\s*(?:d'?avoir\s*|proforma\s*|pro\s*forma\s*)?(?:n\s*[°o]?\.?|no\.?|num(?:ero)?\.?|#)\s*[:]?\s*"
        r"([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)",
        text,
    )
    if not number:
        number = _first(r"فاتور[ةه]\s*(?:رقم|ر\s*\.)\s*:?\s*([0-9A-Z][0-9A-Z/_.\-]*)", text)
    if number:
        f["numero"] = number.rstrip(".-/")

    ht = _amount_after(r"total\s+(?:brut\s+)?h\.?\s?t\.?", text, last=True)
    if ht is None:
        ht = _amount_after(r"montant\s+(?:total\s+)?h\.?\s?t\.?", text, last=True)
    tva_rate = _first(r"t\.?v\.?a\.?\s*\(?\s*(\d{1,2}(?:[.,]\d+)?)\s*%", text)
    tva = _amount_after(r"(?:total|montant)?\s*t\.?v\.?a\.?\s*(?:\(?\s*\d{1,2}(?:[.,]\d+)?\s*%\s*\)?)?", text, last=True)
    timbre = _amount_after(r"(?:droit\s+de\s+)?timbre", text, last=True)
    # "TTC" est souvent lu "TIC", "T1C" ou "TT C" par l'OCR.
    ttc = _amount_after(r"(?:total|montant|net)\s+(?:a\s+payer\s+)?(?:t\.?\s?[t1il]\.?\s?c\b|a\s+payer)", text, last=True)
    if ttc is None:
        ttc = _amount_after(r"(?:montant\s+total|total\s+general|net\s+a\s+payer|المبلغ\s+الإجمالي)", text, last=True)

    if ht is not None:
        f["montant_ht"] = ht
    if tva_rate:
        f["taux_tva"] = float(tva_rate.replace(",", "."))
    if tva is not None and (ht is None or tva < ht):
        f["montant_tva"] = tva
    if timbre is not None and (ttc is None or timbre < ttc):
        f["droit_timbre"] = timbre
    if ttc is not None:
        f["montant_ttc"] = ttc

    m = re.search(
        r"arr[eé]t[eé]e?\s+(?:la\s+)?pr[eé]sente\s+(?:facture|somme)\s+[aà3]\s+la\s+somme\s+de\s*:?\s*([^\n]+)(?:\n([^\n]*))?",
        text, FLAGS,
    )
    if m:
        words = m.group(1)
        continuation = (m.group(2) or "").strip()
        # Le montant en lettres peut etre coupe sur deux lignes (OCR) : on ne rattache la ligne
        # suivante que si la premiere ne se termine pas par la devise et que la suite n'est pas un libelle.
        if (continuation and not re.search(r"(dinars?|algeriens?|centimes?|da)\W*$", words, re.I)
                and ":" not in continuation and not re.search(r"\d", continuation)):
            words = f"{words} {continuation}"
        f["montant_en_lettres"] = re.sub(r"\s+", " ", words).strip(" .")[:300]

    mode = _payment_mode(text)
    if mode:
        f["mode_paiement"] = mode
    due = _date_after(r"(?:echeance|date\s+(?:de\s+)?(?:reglement|paiement|limite))", text)
    if due:
        f["date_echeance"] = due.isoformat()

    client = _first(r"(?:client|doit|facture\s+a|factur[eé]\s+a|destinataire|acheteur)\s*:\s*(.*)", text)
    if not client:  # "Client SARL NOUR" (deux-points perdu par l'OCR)
        client = _first(r"^\s*(?:client|doit|destinataire|acheteur)\s+((?:" + LEGAL_FORMS[2:-2] + r"|M\.|Mme|Monsieur|Madame)\b[^\n]{2,})", text)
    if not client:
        m = re.search(r"^(?:client|doit|destinataire|acheteur)\s*:?\s*$\n\s*(.+)", text, FLAGS)
        client = m.group(1) if m else None
    client = _clean_party(client)
    if client:
        f["client"] = client

    f["presence_prix_unitaire"] = bool(re.search(r"prix\s+unitaire|p\.?\s?u\.?\s?(?:h\.?\s?t)?\b", text, re.I))
    f["presence_designation"] = bool(re.search(r"designation|libelle|description|article|produit|quantite|qte", text, re.I))
    f["presence_cachet"] = bool(re.search(r"cachet|signature|visa", text, re.I))
    ref_cmd = _first(r"(?:bon\s+de\s+commande|commande|b\.?c\.?)\s*(?:n\s*[°o]?\.?|no\.?|ref\.?)\s*:?\s*([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)", text)
    if ref_cmd:
        f["reference_commande"] = ref_cmd
    return f


_NUM_WORDS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7, "huit": 8,
              "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "dix-huit": 18, "vingt-quatre": 24, "trente-six": 36}


def _add_duration(start: date, qty: int, unit: str) -> date:
    unit = unit.lower()
    if unit.startswith("jour"):
        return start + timedelta(days=qty)
    months = qty * 12 if unit.startswith(("an", "annee")) else qty
    year, month = divmod(start.month - 1 + months, 12)
    day = min(start.day, 28)
    return date(start.year + year, month + 1, day) - timedelta(days=1)


def extract_contract(text: str) -> dict:
    f: dict = {}
    number = _first(r"contrat\s*(?:n\s*[°o]?\.?|no\.?|num(?:ero)?\.?|ref(?:erence)?\.?)\s*:?\s*([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)", text)
    if number:
        f["numero"] = number

    title = _first(r"^\s*((?:contrat|convention|bail|avenant)[^\n]{3,90})$", text)
    if title:
        f["intitule"] = title

    m = re.search(r"entre\s+les\s+soussign[eé]s?\s*:?\s*(.+?)d'?\s*une\s+part.*?(?:\bet\b|\n)\s*(.+?)d'?\s*autre\s+part", text, FLAGS | re.S)
    if m:
        p1, p2 = (_clean_party(re.sub(r"\s+", " ", g)) for g in m.groups())
        if p1:
            f["partie_1"] = p1
        if p2:
            f["partie_2"] = re.sub(r"^(?:et\s+)", "", p2, flags=re.I)

    objet = _first(r"objet\s*(?:du\s+(?:present\s+)?contrat)?\s*:\s*([^\n]{5,200})", text)
    if not objet:
        objet = _first(r"article\s+(?:1|premier|01)\s*[:\-–]?\s*(?:objet)?\s*[:\-–]?\s*\n?\s*([^\n]{10,200})", text)
    if objet:
        f["objet"] = objet

    if re.search(r"duree\s+indeterminee|\bcdi\b", text, re.I):
        f["type_duree"] = "CDI / duree indeterminee"
    elif re.search(r"duree\s+determinee|\bcdd\b", text, re.I):
        f["type_duree"] = "CDD / duree determinee"

    start = _date_after([
        r"a\s+compter\s+du|prend\s+effet\s+(?:le|a\s+compter\s+du)|date\s+(?:de\s+)?(?:debut|prise\s+d'effet)|commence\s+le",
        r"\bdu\b",
    ], text)
    end = _date_after([
        r"jusqu'?\s*au|expire\s+le|date\s+(?:de\s+)?(?:fin|expiration|echeance)|prend\s+fin\s+le|se\s+termine\s+le",
        r"\bau\b",
    ], text)
    dur = re.search(
        r"(?:pour\s+une\s+)?dur[eé]e\s+(?:de\s+)?(\d{1,3}|" + "|".join(_NUM_WORDS) + r")\s*(?:\(\s*\d+\s*\))?\s*(mois|ans?|annees?|jours)",
        text, re.I,
    )
    if dur:
        qty = int(dur.group(1)) if dur.group(1).isdigit() else _NUM_WORDS[dur.group(1).lower()]
        f["duree"] = f"{qty} {dur.group(2).lower()}"
        if start and not end:
            end = _add_duration(start, qty, dur.group(2))
            f["date_fin_calculee"] = True
    if start:
        f["date_debut"] = start.isoformat()
    if end and (not start or end > start):
        f["date_fin"] = end.isoformat()

    f["tacite_reconduction"] = bool(re.search(r"tacite(?:ment)?\s+reconduc", text, re.I))
    f["mention_signature"] = bool(re.search(r"lu\s+et\s+approuv|signature|signe", text, re.I))

    for label, key in [
        (r"salaire\s+(?:mensuel\s+)?(?:de\s+base\s+)?(?:brut\s+)?", "salaire"),
        (r"loyer\s+(?:mensuel\s+)?", "loyer"),
        (r"(?:montant|prix|valeur)\s+(?:global\s+|total\s+)?(?:du\s+(?:present\s+)?(?:contrat|marche))?", "montant"),
    ]:
        value = _amount_after(label, text)
        if value:
            f[key] = value
    period = _first(r"p[eé]riode\s+d'?essai\s+(?:de\s+)?(\d+\s*(?:mois|jours))", text)
    if period:
        f["periode_essai"] = period
    juridiction = _first(r"tribunal\s+(?:de\s+|d'\s*)?([A-Z][\w' -]{2,40})", text)
    if juridiction:
        f["juridiction"] = juridiction
    return f


def extract_payslip(text: str) -> dict:
    f: dict = {}
    for label, key in [(r"salaire\s+de\s+base", "salaire_base"), (r"net\s+a\s+payer", "net_a_payer"),
                       (r"\birg\b", "irg"), (r"retenue\s+s\.?\s?s\.?|cnas\s+\d", "retenue_securite_sociale")]:
        value = _amount_after(label, text, last=(key == "net_a_payer"))
        if value is not None:
            f[key] = value
    period = _first(r"(?:periode|mois)\s*(?:de\s+paie)?\s*:?\s*((?:" + "|".join(MONTHS) + r")\s+\d{4}|\d{2}/\d{4})", text)
    if period:
        f["periode"] = period
    matricule = _first(r"matricule\s*:?\s*([A-Z0-9-]{2,20})", text)
    if matricule:
        f["matricule"] = matricule
    employee = _first(r"(?:nom\s+et\s+pr[eé]nom|salari[eé]|employ[eé])\s*:\s*([^\n]{3,60})", text)
    if employee:
        f["salarie"] = employee
    return f


def extract_bank(text: str) -> dict:
    f: dict = {}
    for label, key in [(r"(?:ancien\s+solde|solde\s+initial|solde\s+precedent)", "solde_initial"),
                       (r"(?:nouveau\s+solde|solde\s+final|solde\s+au)", "solde_final")]:
        value = _amount_after(label, text, last=(key == "solde_final"))
        if value is not None:
            f[key] = value
    bank = _first(r"\b(BNA|BEA|CPA|BDL|BADR|CNEP|AGB|BNP\s+Paribas\s+El\s+Djazair|Societe\s+Generale\s+Algerie|Al\s+Baraka|Trust\s+Bank|Natixis|Housing\s+Bank|Algerie\s+Poste|CCP)\b", text)
    if bank:
        f["banque"] = bank
    return f


def extract_admin(text: str) -> dict:
    f: dict = {}
    objet = _first(r"objet\s*:\s*([^\n]{4,200})", text)
    if objet:
        f["objet"] = objet
    org = _first(r"^\s*((?:minist[eè]re|wilaya|commune|direction|agence|caisse|centre\s+national|cnrc|cnas|casnos|dgi)[^\n]{0,90})$", text)
    if org:
        f["organisme"] = org
    ref = _first(r"(?:r[eé]f(?:erence)?|n\s*°|^\s*n\s*[o°]?\s*:)\s*:?\s*([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)", text)
    if ref:
        f["numero"] = ref
    validity = _date_after(r"(?:valable\s+jusqu'?\s*au|date\s+d'?expiration|expire\s+le)", text)
    if validity:
        f["date_fin"] = validity.isoformat()
    return f


def extract_generic_number(text: str) -> str | None:
    return _first(r"\b(?:n\s*°|no\.|num[eé]ro|r[eé]f[eé]rence|r[eé]f\.)\s*:?\s*([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)", text)


EXTRACTORS = {
    "facture": extract_invoice,
    "devis_proforma": extract_invoice,
    "bon_commande": extract_invoice,
    "bon_livraison": extract_invoice,
    "contrat": extract_contract,
    "fiche_paie": extract_payslip,
    "releve_bancaire": extract_bank,
    "document_administratif": extract_admin,
}


LAW_REFERENCE = re.compile(
    r"\b(?:loi|ordonnance|decret(?:\s+(?:executif|presidentiel|legislatif))?|arrete(?:\s+interministeriel)?)"
    r"\s+(?:n\s*[°o]?\.?\s*)?\d{2,4}\s*[-/]\s*\d{1,4}(?:\s+du\s+" + ANY_DATE + r")?",
    re.IGNORECASE,
)


def extract_fields(raw_text: str, category: str, language: str | None = None) -> dict:
    """
    Point d'entree : champs communs + champs specifiques a la categorie + champs
    complementaires + lignes de detail + metadonnees derivees (titre, langue,
    mots-cles, wilaya, periode, devise...).
    """
    from .enrich import EXTRAS, derived_metadata
    from .line_items import extract_line_items, summarize

    # Les references de textes de loi ("loi n 90-11 du 21 avril 1990") ne sont ni des dates ni des numeros du document.
    text = LAW_REFERENCE.sub(" ", strip_accents(raw_text or ""))
    fields = extract_common(text)
    if category == "contrat":
        fields.pop("emetteur", None)
    specific = EXTRACTORS.get(category)
    if specific:
        fields.update(specific(text))
    extras = EXTRAS.get(category)
    if extras:
        for key, value in extras(text).items():
            fields.setdefault(key, value)
    if category in {"facture", "devis_proforma", "bon_commande", "bon_livraison"}:
        fields.update(summarize(extract_line_items(text, allow_quantity_only=category.startswith("bon_"))))
    if "numero" not in fields:
        number = _first(r"(?:bon\s+de\s+(?:commande|livraison|reception)|devis|pro\s*-?\s*forma|avoir)\s*"
                        r"(?:n\s*[°o]?\.?|no\.?|num(?:ero)?\.?)\s*:?\s*([A-Z0-9][A-Z0-9/_.\-]*\d[A-Z0-9/_.\-]*)", text)
        if number:
            fields["numero"] = number
    if "numero" not in fields:
        number = extract_generic_number(text)
        if number:
            fields["numero"] = number
    for key, value in derived_metadata(raw_text or "", fields, language).items():
        fields.setdefault(key, value)
    return fields
