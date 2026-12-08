"""
Export de la liste des documents en CSV (separateur ";", virgule decimale,
UTF-8 avec BOM : s'ouvre directement dans Excel en francais).
"""
from __future__ import annotations

import csv
import io

from ..models import Document
from .classifier import category_label


def _fr_number(value) -> str:
    if value is None or value == "":
        return ""
    try:
        return f"{float(value):.2f}".replace(".", ",")
    except (TypeError, ValueError):
        return str(value)


def documents_csv(docs: list[Document]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(["Reference", "Fichier", "Categorie", "Numero", "Date", "Montant", "Statut", "Source", "Etiquettes",
                     "Archive le", "Conserver jusqu'au"])
    for d in docs:
        writer.writerow([d.reference, d.filename, category_label(d.category), d.doc_number or "",
                         d.doc_date.isoformat() if d.doc_date else "", _fr_number(d.amount_ttc), d.status, d.source,
                         ", ".join(d.tags or []), d.archived_at.date().isoformat() if d.archived_at else "",
                         d.retention_until.isoformat() if d.retention_until else ""])
    return ("﻿" + buf.getvalue()).encode("utf-8")
