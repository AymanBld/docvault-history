"""
Lignes de detail d'une facture, d'un devis ou d'un bon :
designation, quantite, prix unitaire HT exact et montant de la ligne.

Une ligne n'est retenue que si elle est coherente (quantite x prix unitaire
= montant, a 1 % pres) : on evite ainsi de prendre une adresse ou un total
pour un article. Pour les bons de commande / livraison (souvent sans prix),
les lignes "designation + quantite" sont aussi reconnues.
"""
from __future__ import annotations

import re

from .amounts import AMOUNT_PATTERN, parse_amount

_EXCLUDE = re.compile(
    r"^\s*(?:sous[- ]?)?total|^\s*t\.?v\.?a|^\s*montant|^\s*net\b|^\s*droit|^\s*timbre|^\s*remise|^\s*arret|"
    r"^\s*designation|^\s*capital|^\s*rc\b|^\s*nif|^\s*nis|^\s*rib|^\s*tel|^\s*solde|^\s*salaire|^\s*retenue|^\s*irg",
    re.IGNORECASE,
)
_PRICED = re.compile(
    rf"^\s*(?P<designation>[^\n]*?[A-Za-z؀-ۿ][^\n]*?)\s+(?P<qte>\d{{1,6}}(?:[.,]\d{{1,3}})?)\s+"
    rf"(?P<pu>{AMOUNT_PATTERN})\s+(?P<total>{AMOUNT_PATTERN})\s*(?:DA|DZD)?\s*$",
    re.MULTILINE,
)
_HEADER = re.compile(r"designation|libelle|article|quantit|qte", re.IGNORECASE)
_QTY_LINE = re.compile(
    r"^\s*(?P<designation>[A-Za-z؀-ۿ][^\n]{1,80}?)\s+(?P<qte>\d{1,6})\s*(?:u|unites?|pcs|kg|l)?\s*$",
    re.IGNORECASE,
)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.5, 0.01 * max(abs(a), abs(b)))


def extract_line_items(text: str, allow_quantity_only: bool = False) -> list[dict]:
    items: list[dict] = []
    for m in _PRICED.finditer(text):
        designation = re.sub(r"\s+", " ", m.group("designation")).strip(" .:-|")
        if len(designation) < 2 or _EXCLUDE.search(designation):
            continue
        qty = parse_amount(m.group("qte"))
        unit = parse_amount(m.group("pu"))
        total = parse_amount(m.group("total"))
        if not qty or not unit or not total or not _close(qty * unit, total) or "capital" in designation.lower():
            continue
        items.append({"designation": designation[:120], "quantite": qty, "prix_unitaire": unit, "montant": total})

    if not items and allow_quantity_only:
        # Bons sans prix : lignes "designation quantite" situees sous l'en-tete du tableau.
        in_table = False
        for line in text.splitlines():
            if _HEADER.search(line) and not re.search(r"\d", line):
                in_table = True
                continue
            if not in_table:
                continue
            m = _QTY_LINE.match(line)
            if not m or _EXCLUDE.search(line) or re.match(r"\s*(?:date|visa|signature|cachet)", line, re.I):
                if items:
                    break
                continue
            items.append({"designation": m.group("designation").strip(" .:-|")[:120], "quantite": float(m.group("qte"))})
    return items[:100]


def summarize(items: list[dict]) -> dict:
    if not items:
        return {}
    priced = [i for i in items if "montant" in i]
    out: dict = {"lignes": items, "nombre_articles": len(items),
                 "quantite_totale": round(sum(i.get("quantite") or 0 for i in items), 3)}
    if priced:
        out["total_lignes_ht"] = round(sum(i["montant"] for i in priced), 2)
        top = max(priced, key=lambda i: i["montant"])
        out["article_principal"] = top["designation"]
        out["prix_unitaire_max"] = max(i["prix_unitaire"] for i in priced)
    return out
