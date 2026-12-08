"""
Classification des documents (WBS 5.1).

Classifieur explicable a base de regles ponderees, concu pour les documents
d'entreprise algeriens (francais, anglais et arabe). Chaque categorie possede
des indices (expressions regulieres appliquees au texte normalise : minuscules,
sans accents) avec un poids. Les indices trouves dans l'en-tete du document
(debut du texte, la ou figure le titre) comptent double. Des poids negatifs
evitent les confusions classiques (ex. "facture proforma" n'est pas une
facture, un "net a payer" de bulletin de paie n'est pas une facture).

Robustesse aux erreurs d'OCR :
  * le texte est d'abord "repare" (lettres espacees "F A C T U R E",
    chiffres pris pour des lettres "C0NTRAT", mots coupes en fin de ligne) ;
  * les mots-titres (facture, invoice, contrat, agreement...) sont aussi
    reconnus a une lettre pres ("factuer", "contrst"), avec un poids reduit.

"Autre document" n'est qu'un dernier recours : des qu'une categorie a un
indice positif suffisant, elle est proposee, avec une confiance faible si le
signal est faible (le document passe alors en validation humaine au lieu
d'etre range dans "Autre").

Le resultat expose les indices retenus : l'utilisateur voit POURQUOI le
document a ete classe ainsi, et peut corriger la categorie avant archivage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .text_utils import normalize

HEADER_CHARS = 600       # zone de titre
HEADER_BOOST = 2.0
MIN_SCORE = 4.0          # signal net : confiance calculee normalement
WEAK_SCORE = 2.0         # signal faible : categorie proposee, confiance plafonnee (validation humaine)
WEAK_CONFIDENCE_CAP = 0.45
FUZZY_FACTOR = 0.75      # un mot-titre reconnu a une lettre pres compte pour 75 %


@dataclass(frozen=True)
class Category:
    code: str
    label: str
    icon: str
    folder: str  # dossier d'archive (Nextcloud)


CATEGORIES: dict[str, Category] = {c.code: c for c in [
    Category("facture", "Facture", "receipt", "Factures"),
    Category("devis_proforma", "Devis / Facture proforma", "calculator", "Devis_Proformas"),
    Category("bon_commande", "Bon de commande", "cart", "Bons_de_commande"),
    Category("bon_livraison", "Bon de livraison", "truck", "Bons_de_livraison"),
    Category("contrat", "Contrat", "signature", "Contrats"),
    Category("fiche_paie", "Bulletin de paie", "wallet", "Bulletins_de_paie"),
    Category("releve_bancaire", "Releve bancaire", "bank", "Releves_bancaires"),
    Category("document_administratif", "Document administratif", "stamp", "Documents_administratifs"),
    Category("autre", "Autre document", "file", "Divers"),
]}


def category_label(code: str | None) -> str:
    return CATEGORIES.get(code or "autre", CATEGORIES["autre"]).label


# (motif, poids) : motifs appliques au texte normalise (voir text_utils.normalize).
RULES: dict[str, list[tuple[str, float]]] = {
    "facture": [
        # francais
        (r"\bfacture\b", 4), (r"\bfacture\s*(n|no|num|numero)\b", 4), (r"فاتوره", 5),
        (r"arrete[e]?\s+(la\s+)?presente\s+facture", 6), (r"montant\s+t\.?t\.?c", 3), (r"total\s+t\.?t\.?c", 3),
        (r"total\s+h\.?t\b", 2), (r"\bt\.?v\.?a\b", 2), (r"droit\s+de\s+timbre", 3), (r"net\s+a\s+payer", 1.5),
        (r"\bn\.?i\.?f\b", 1.5), (r"\bn\.?i\.?s\b", 1), (r"\br\.?c\b", 0.5), (r"article\s+d'?\s*imposition", 1.5),
        (r"prix\s+unitaire", 1.5), (r"\bp\.?u\.?\s*h\.?t", 1.5), (r"mode\s+de\s+(paiement|reglement)", 1.5),
        (r"\bdoit\b", 0.5), (r"facture\s+d'?avoir", 2), (r"\bdesignation\b", 1), (r"\b(qte|quantite)\b", 0.5),
        (r"montant\s+h\.?t\b", 1.5),
        # anglais
        (r"\binvoice\b", 4), (r"\b(tax|commercial|sales)\s+invoice\b", 3),
        (r"\binvoice\s*(no|number|num|#|date)\b", 4), (r"\bbill(ed)?\s+to\b", 3),
        (r"\b(amount|total|balance)\s+due\b", 3), (r"\bsub\s*-?\s*total\b", 2), (r"\bv\.?a\.?t\b", 2),
        (r"\bunit\s+price\b", 1.5), (r"\bpayment\s+terms\b", 1.5), (r"\bdue\s+date\b", 1), (r"\bqty\b", 1),
        (r"\btotal\s+amount\b", 1), (r"\bcredit\s+note\b", 2),
        # pas une facture
        (r"pro\s*-?\s*forma", -9), (r"\bdevis\b", -3), (r"\bquotation\b", -3), (r"bulletin\s+de\s+(paie|salaire)", -8),
        (r"\bpay\s*slip\b", -8),
    ],
    "devis_proforma": [
        (r"pro\s*-?\s*forma", 9), (r"\bdevis\b", 6), (r"offre\s+de\s+prix", 5), (r"validite\s+de\s+l'?offre", 4),
        (r"\bvalable\s+\d+\s+jours", 3), (r"فاتوره\s+شكليه", 8), (r"عرض\s+سعر", 6),
        (r"montant\s+t\.?t\.?c", 1), (r"\bt\.?v\.?a\b", 1),
        (r"\bquotation\b", 7), (r"\bquote\s*(no|number|#|ref)\b", 5), (r"\bprice\s+(quote|offer)\b", 5),
        (r"\bestimate\b", 3), (r"\bvalid\s+(for\s+\d+\s+days|until)\b", 3),
    ],
    "bon_commande": [
        (r"bon\s+de\s+commande", 9), (r"\bb\.?c\.?\s*n", 2), (r"commande\s+n", 3), (r"date\s+de\s+livraison\s+souhaitee", 3),
        (r"وصل\s+طلب|طلب\s+شراء|سند\s+طلب", 7), (r"quantite\s+commandee", 3),
        (r"\bpurchase\s+order\b", 9), (r"\bp\.?o\.?\s*(no|number|#)\b", 3), (r"\bordered\s+qty\b", 2),
    ],
    "bon_livraison": [
        (r"bon\s+de\s+livraison", 9), (r"\bb\.?l\.?\s*n", 2), (r"quantite\s+livree", 4), (r"recu\s+(par|conforme)", 2),
        (r"transporteur", 1.5), (r"وصل\s+(ال)?تسليم|سند\s+(ال)?تسليم", 7), (r"bon\s+de\s+transfert", 6),
        (r"\bdelivery\s+(note|slip|order)\b", 9), (r"\bpacking\s+(list|slip)\b", 6), (r"\bgoods\s+received\b", 4),
        (r"\b(delivered|received)\s+by\b", 2),
    ],
    "contrat": [
        # francais
        (r"\bcontrat\b", 5), (r"\bعقد\b", 6), (r"entre\s+les\s+soussigne", 6), (r"il\s+a\s+ete\s+convenu", 5),
        (r"d'?une\s+part", 2), (r"d'?autre\s+part", 2), (r"\barticle\s+(1|premier|01)\b", 3),
        (r"objet\s+du\s+(present\s+)?contrat", 4), (r"fait\s+en\s+(deux|trois|\d+)\s+exemplaires", 4),
        (r"lu\s+et\s+approuve", 3), (r"resiliation", 2.5), (r"duree\s+du\s+contrat", 3), (r"\bconvention\b", 3),
        (r"\bbail\b", 3), (r"\bavenant\b", 3), (r"loi\s+n?\s*°?\s*90\s*-\s*11", 4), (r"periode\s+d'?essai", 3),
        (r"\bci-?apres\s+(denomme|designe|appele)", 4), (r"الطرف\s+الاول|الطرف\s+الثاني", 5),
        (r"les\s+parties\s+(conviennent|s'?engagent|ont\s+convenu)", 4), (r"le\s+present\s+(contrat|accord)", 3),
        (r"conditions\s+generales", 1.5), (r"\bclauses?\b", 1.5), (r"signature\s+des\s+parties", 2),
        (r"\baccord\s+de\s+partenariat\b", 4), (r"\bcontractant", 2),
        # anglais
        (r"\b(contract|agreement)\b", 5), (r"\bentered\s+into\b", 5), (r"\bby\s+and\s+between\b", 6),
        (r"\bhereinafter\b", 4), (r"\b(the\s+)?parties\s+(hereby\s+)?agree\b", 5), (r"\bwhereas\b", 3),
        (r"\bin\s+witness\s+whereof\b", 4), (r"\bgoverning\s+law\b", 3), (r"\btermination\b", 2.5),
        (r"\bterms\s+and\s+conditions\b", 1.5), (r"\beffective\s+date\b", 2), (r"\bshall\b", 1),
        (r"\bsigned\s+in\s+(two|three|\d+)\b", 3), (r"\bsignature\s+of\s+the\s+parties\b", 2),
        (r"\b(lease|employment|service|services|sales?|supply|non-?disclosure|partnership)\s+(agreement|contract)\b", 3),
    ],
    "fiche_paie": [
        (r"bulletin\s+de\s+(paie|salaire)", 10), (r"fiche\s+de\s+paie", 10), (r"salaire\s+de\s+base", 4),
        (r"\birg\b", 3), (r"\bcnas\b", 1.5), (r"retenue\s+s\.?s", 4), (r"cotisation", 1.5),
        (r"net\s+a\s+payer", 1), (r"\bmatricule\b", 1.5), (r"كشف\s+(ال)?راتب|قسيمه\s+(ال)?اجر", 9),
        (r"periode\s+de\s+paie", 4), (r"\bprimes?\b", 1), (r"\bindemnite", 1),
        (r"\bpay\s*slip\b|\bsalary\s+slip\b|\bpay\s+stub\b", 10), (r"\b(basic|gross)\s+salary\b", 4),
        (r"\bnet\s+pay\b", 3), (r"\bpay\s+period\b", 4),
    ],
    "releve_bancaire": [
        (r"releve\s+de\s+compte", 9), (r"extrait\s+de\s+compte", 8), (r"solde\s+(crediteur|debiteur|initial|final)", 5),
        (r"\brib\b", 2), (r"\biban\b", 2), (r"ancien\s+solde", 4), (r"nouveau\s+solde", 4),
        (r"\b(bna|bea|cpa|bdl|badr|cnep)\b", 1.5), (r"كشف\s+(ال)?حساب", 8), (r"\bdebit\b.*\bcredit\b", 2),
        (r"\b(bank|account)\s+statement\b", 9), (r"\b(opening|closing)\s+balance\b", 5),
    ],
    "document_administratif": [
        (r"\battestation\b", 6), (r"\bcertificat\b", 5), (r"registre\s+(du|de)\s+commerce", 4), (r"\bextrait\b", 2),
        (r"proces[-\s]+verbal", 6), (r"\bdecision\b", 3), (r"\bprocuration\b", 6), (r"\barrete\b(?!e)", 2),
        (r"republique\s+algerienne\s+democratique\s+et\s+populaire", 3), (r"الجمهوريه\s+الجزائريه", 3),
        (r"\bministere\b", 2), (r"\bwilaya\b", 1.5), (r"\bcommune\b", 1), (r"\bcasnos\b", 2),
        (r"mise\s+a\s+jour", 2), (r"carte\s+d'?immatriculation\s+fiscale", 6), (r"\bstatuts?\b\s+de\s+la\s+societe", 6),
        (r"شهاده|محضر|مقرر|وكاله|سجل\s+تجاري", 5), (r"\bnote\s+de\s+service\b", 5), (r"\bcirculaire\b", 4),
        (r"\bdemande\s+de\b", 2), (r"\bobjet\s*:", 1),
        (r"\bcertificate\b", 5), (r"\bpower\s+of\s+attorney\b", 6), (r"\bminutes\s+of\s+(the\s+)?meeting\b", 6),
    ],
}

# Mots-titres reconnus aussi a une lettre pres (erreur d'OCR) : mot -> (categorie, poids)
FUZZY_TITLES: dict[str, tuple[str, float]] = {
    "facture": ("facture", 4), "invoice": ("facture", 4),
    "contrat": ("contrat", 5), "contract": ("contrat", 5), "agreement": ("contrat", 5), "convention": ("contrat", 3),
    "proforma": ("devis_proforma", 6), "quotation": ("devis_proforma", 6),
    "livraison": ("bon_livraison", 3), "commande": ("bon_commande", 2),
    "attestation": ("document_administratif", 4), "certificat": ("document_administratif", 4),
    "certificate": ("document_administratif", 4),
}

SUBTYPES: dict[str, list[tuple[str, str]]] = {
    "contrat": [
        ("contrat_travail_cdd", r"duree\s+determinee|\bcdd\b|\bfixed[\s-]+term\b"),
        ("contrat_travail_cdi", r"duree\s+indeterminee|\bcdi\b|\b(indefinite|permanent)\s+(term|employment)\b"),
        ("contrat_travail", r"contrat\s+de\s+travail|\bemployeur\b.*\bsalarie|عقد\s+عمل"
                            r"|employment\s+(contract|agreement)|\bemployer\b.*\bemployee\b"),
        ("bail", r"\bbail\b|\bbailleur\b|\bpreneur\b|\bloyer\b|عقد\s+(ال)?ايجار|\blease\b|\blandlord\b|\brent\b"),
        ("contrat_prestation", r"prestation\s+de\s+services?|\bprestataire\b|\bservices?\s+agreement\b"
                               r"|\bservice\s+provider\b|\bthe\s+provider\b"),
        ("contrat_vente", r"contrat\s+de\s+vente|\bvendeur\b.*\bacquereur|\bacheteur\b|\bsales?\s+(contract|agreement)\b"
                          r"|\bseller\b.*\bbuyer\b"),
        ("contrat_maintenance", r"\bmaintenance\b"),
        ("convention", r"\bconvention\b"),
        ("avenant", r"\bavenant\b"),
    ],
    "facture": [
        ("facture_avoir", r"facture\s+d'?avoir|\bavoir\b\s+n|\bcredit\s+note\b"),
        ("facture_recapitulative", r"facture\s+recapitulative"),
    ],
    "document_administratif": [
        ("attestation", r"\battestation\b|شهاده"),
        ("certificat", r"\bcertificat\b|\bcertificate\b"),
        ("proces_verbal", r"proces[-\s]+verbal|محضر"),
        ("registre_commerce", r"registre\s+(du|de)\s+commerce|سجل\s+تجاري"),
        ("procuration", r"\bprocuration\b|وكاله|power\s+of\s+attorney"),
        ("decision", r"\bdecision\b|مقرر"),
        ("note_service", r"note\s+de\s+service"),
    ],
}

_COMPILED = {cat: [(re.compile(p), w, p) for p, w in rules] for cat, rules in RULES.items()}
_COMPILED_SUB = {cat: [(code, re.compile(p)) for code, p in rules] for cat, rules in SUBTYPES.items()}


@dataclass
class Classification:
    category: str
    subcategory: str | None
    confidence: float                      # 0..1
    scores: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "subcategory": self.subcategory,
            "confidence": self.confidence,
            "scores": self.scores,
            "evidence": self.evidence,
        }


# --------------------------------------------------------------- texte robuste

_SPACED = re.compile(r"\b(?:[a-z] ){3,}[a-z]\b")                 # "f a c t u r e"
_HYPHEN_BREAK = re.compile(r"(\w)-\s*\n\s*(\w)")                 # "fac-\nture"
_DIGIT_IN_WORD = re.compile(r"(?<=[a-z])[01](?=[a-z])|(?<=\b[a-z])[01](?=[a-z]{2})|(?<=[a-z]{2})[01]\b")
_DIGIT_AS_LETTER = {"0": "o", "1": "l"}
_WORD = re.compile(r"[a-z]{5,}")


def repair_ocr_text(raw_text: str) -> str:
    """Texte normalise ou les erreurs d'OCR typiques sont corrigees (classification uniquement)."""
    text = normalize(_HYPHEN_BREAK.sub(r"\1\2", raw_text or ""))
    text = _SPACED.sub(lambda m: m.group(0).replace(" ", ""), text)
    text = _DIGIT_IN_WORD.sub(lambda m: _DIGIT_AS_LETTER[m.group(0)], text)
    return text.replace("|", "l")


def _within_one_edit(a: str, b: str) -> bool:
    """Vrai si a et b different d'au plus une lettre (substitution, ajout, suppression ou inversion)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diff = [i for i in range(la) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    if la > lb:
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def _fuzzy_titles(text: str, header: str) -> dict[str, list[tuple[str, float]]]:
    """Mots-titres mal lus ("factuer", "c0ntract" deja repare...) : (mot lu, poids) par categorie."""
    found: dict[str, list[tuple[str, float]]] = {}
    exact = set(_WORD.findall(text))
    header_words = set(_WORD.findall(header))
    for title, (category, weight) in FUZZY_TITLES.items():
        if title in exact:
            continue  # deja compte par les regles exactes
        for word in exact:
            if word in FUZZY_TITLES or word == title + "s":
                continue  # autre mot-titre bien lu ("contrat" n'est pas "contract" mal lu), ou simple pluriel
            if abs(len(word) - len(title)) <= 1 and word[0] == title[0] and _within_one_edit(word, title):
                boost = HEADER_BOOST if word in header_words else 1.0
                found.setdefault(category, []).append((word, weight * FUZZY_FACTOR * boost))
                break
    return found


def _score(text: str, header: str) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores: dict[str, float] = {}
    evidence: dict[str, list[str]] = {}
    for cat, rules in _COMPILED.items():
        total = 0.0
        found: list[str] = []
        for regex, weight, _pattern in rules:
            match = regex.search(text)
            if not match:
                continue
            boost = HEADER_BOOST if (weight > 0 and regex.search(header)) else 1.0
            total += weight * boost
            if weight > 0:
                found.append(match.group(0).strip())
        scores[cat] = total
        evidence[cat] = found
    for cat, hits in _fuzzy_titles(text, header).items():
        for word, weight in hits:
            scores[cat] += weight
            evidence[cat].append(f"{word} (lecture approchee)")
    return {cat: round(v, 2) for cat, v in scores.items()}, evidence


def classify(raw_text: str, filename: str = "") -> Classification:
    text = repair_ocr_text(raw_text)
    # Le nom de fichier est un indice faible mais utile ("Facture_2026_015.pdf").
    text_with_name = f"{normalize(filename.replace('_', ' ').replace('-', ' '))} \n {text}"
    header = text[:HEADER_CHARS]
    scores, evidence = _score(text_with_name, header)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best, best_score = ranked[0]
    second_score = max(ranked[1][1], 0.0) if len(ranked) > 1 else 0.0

    # "Autre" en dernier recours seulement : aucun indice, ou egalite parfaite entre deux categories.
    if best_score < WEAK_SCORE or best_score <= second_score:
        return Classification("autre", None, round(min(0.5, max(best_score, 0) / MIN_SCORE * 0.5), 2), scores, [])

    # Confiance = force absolue du signal x marge sur la 2e categorie.
    strength = min(1.0, best_score / 18.0)
    margin = (best_score - second_score) / best_score
    confidence = round(max(0.05, min(0.99, 0.35 + 0.4 * strength + 0.25 * margin)), 2)
    if best_score < MIN_SCORE:
        # Signal faible : on propose la categorie, mais la validation humaine sera demandee.
        confidence = min(confidence, WEAK_CONFIDENCE_CAP)

    subcategory = None
    for code, regex in _COMPILED_SUB.get(best, []):
        if regex.search(text):
            subcategory = code
            break

    return Classification(best, subcategory, confidence, scores, evidence[best][:8])
