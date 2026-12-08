"""
Recherche en langage naturel (sans service externe ni modele de langue).

Exemples compris :
  "factures de baraka en mars 2026"
  "contrats qui expirent cette annee"
  "factures de plus de 100 000 DA"
  "factures d'achat du mois dernier a valider"
La phrase est decomposee en filtres (categorie, periode, montants, statut,
sens) ; les mots restants deviennent la recherche plein texte.
L'interpretation est renvoyee pour etre affichee (et corrigee) dans l'interface.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .amounts import parse_amount
from .text_utils import normalize

MONTHS = {"janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7, "aout": 8,
          "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12}
CATEGORY_WORDS = [
    (r"bons?\s+de\s+commande", "bon_commande"), (r"bons?\s+de\s+livraison", "bon_livraison"),
    (r"(?:factures?\s+)?pro\s*-?\s*formas?|devis", "devis_proforma"),
    (r"bulletins?\s+de\s+(?:paie|salaire)|fiches?\s+de\s+paie", "fiche_paie"),
    (r"releves?\s+(?:bancaires?|de\s+compte)", "releve_bancaire"),
    (r"attestations?|certificats?|documents?\s+administratifs?|proces[- ]verbal", "document_administratif"),
    (r"factures?", "facture"), (r"contrats?|baux|bail|conventions?", "contrat"),
]
STOP = {"les", "des", "de", "du", "la", "le", "l", "d", "en", "et", "a", "au", "aux", "qui", "pour", "par", "avec",
        "mes", "nos", "tous", "toutes", "tout", "dont", "sur", "que", "un", "une", "entre", "chez", "fournisseur",
        "client", "documents", "document", "montre", "affiche", "trouve", "cherche"}


@dataclass
class Interpretation:
    filters: dict = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)
    text: str = ""


def _month_range(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return start, end


def interpret(query: str, today: date | None = None) -> Interpretation:
    today = today or date.today()
    text = normalize(query).replace("’", "'")
    out = Interpretation()

    def consume(pattern: str) -> re.Match | None:
        nonlocal text
        m = re.search(pattern, text)
        if m:
            text = (text[:m.start()] + " " + text[m.end():]).strip()
        return m

    for pattern, code in CATEGORY_WORDS:
        if consume(rf"\b(?:{pattern})\b"):
            out.filters["categorie"] = code
            out.labels.append(f"Categorie : {code}")
            break

    if consume(r"\b(?:d'?\s*achats?|achats?|fournisseurs?)\b"):
        out.filters["sens"] = "achat"
        out.labels.append("Sens : achats")
    elif consume(r"\b(?:de\s+ventes?|ventes?|clients?)\b"):
        out.filters["sens"] = "vente"
        out.labels.append("Sens : ventes")
    if consume(r"\ba\s+valider\b"):
        out.filters["statut"] = "a_valider"
        out.labels.append("Statut : a valider")
    elif consume(r"\barchives?\b"):
        out.filters["statut"] = "archive"
        out.labels.append("Statut : archives")
    elif consume(r"\ben\s+erreur\b"):
        out.filters["statut"] = "erreur"
        out.labels.append("Statut : en erreur")
    if consume(r"\b(?:qui\s+)?(?:expire[nt]*|arrivent?\s+a\s+(?:echeance|terme)|a\s+echeance)\b"):
        out.filters["expire"] = True
        out.labels.append("Echeance proche")

    amount = r"(\d[\d .,]*)\s*(?:da|dzd|dinars?)?"
    m = consume(rf"\bentre\s+{amount}\s+et\s+{amount}")
    if m:
        out.filters["montant_min"], out.filters["montant_max"] = parse_amount(m.group(1)), parse_amount(m.group(2))
        out.labels.append(f"Montant : {m.group(1).strip()} a {m.group(2).strip()} DA")
    else:
        m = consume(rf"\b(?:de\s+)?(?:plus\s+de|superieure?s?\s+a|>\s*|au\s+moins)\s*{amount}")
        if m:
            out.filters["montant_min"] = parse_amount(m.group(1))
            out.labels.append(f"Montant >= {m.group(1).strip()} DA")
        m = consume(rf"\b(?:de\s+)?(?:moins\s+de|inferieure?s?\s+a|<\s*|au\s+plus)\s*{amount}")
        if m:
            out.filters["montant_max"] = parse_amount(m.group(1))
            out.labels.append(f"Montant <= {m.group(1).strip()} DA")

    month_names = "|".join(MONTHS)
    m = consume(rf"\b(?:en\s+|de\s+|du\s+mois\s+de\s+)?({month_names})\s+(20\d{{2}})\b")
    if m:
        start, end = _month_range(int(m.group(2)), MONTHS[m.group(1)])
        out.filters.update(date_min=start, date_max=end)
        out.labels.append(f"Periode : {m.group(1)} {m.group(2)}")
    elif consume(r"\b(?:du\s+|ce\s+)mois(?:\s+en\s+cours)?\b(?!\s+dernier)"):
        out.filters.update(dict(zip(("date_min", "date_max"), _month_range(today.year, today.month))))
        out.labels.append("Periode : ce mois")
    elif consume(r"\b(?:du\s+)?mois\s+dernier\b"):
        prev = today.replace(day=1) - timedelta(days=1)
        out.filters.update(dict(zip(("date_min", "date_max"), _month_range(prev.year, prev.month))))
        out.labels.append("Periode : mois dernier")
    elif consume(r"\b(?:cette\s+annee|annee\s+en\s+cours)\b"):
        out.filters.update(date_min=date(today.year, 1, 1), date_max=date(today.year, 12, 31))
        out.labels.append(f"Periode : {today.year}")
    elif consume(r"\b(?:l'?\s*)?annee\s+derniere\b"):
        out.filters.update(date_min=date(today.year - 1, 1, 1), date_max=date(today.year - 1, 12, 31))
        out.labels.append(f"Periode : {today.year - 1}")
    else:
        m = consume(r"\b(?:en\s+|de\s+)?(20\d{2})\b")
        if m:
            year = int(m.group(1))
            out.filters.update(date_min=date(year, 1, 1), date_max=date(year, 12, 31))
            out.labels.append(f"Periode : {year}")

    words = [w for w in re.findall(r"[\w'-]+", text) if w not in STOP and len(w) > 1]
    out.text = " ".join(words)
    if out.text:
        out.labels.append(f"Texte : {out.text}")
    return out


def looks_natural(query: str) -> bool:
    """Vrai si la requete contient des indices de langage naturel (sinon : recherche plein texte classique)."""
    q = normalize(query)
    return bool(re.search(r"\b(factures?|contrats?|devis|bons?|bulletins?|releves?|attestations?|"
                          r"plus\s+de|moins\s+de|entre|mois|annee|20\d{2}|a\s+valider|archives?|achats?|ventes?)\b", q)) \
        and len(q.split()) >= 2
