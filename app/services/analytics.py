"""
Indicateurs sur les documents pour le tableau de bord et l'API :

  * nombre de documents par categorie ;
  * documents importes (interface, API, e-mail, dossier...) / envoyes par l'agent de facturation (bus du noyau) ;
  * documents dans le temps (par mois de depot) ;
  * nombre de documents par statut.

Les versions remplacees ne sont pas comptees (un document corrige compte une seule fois).
"""
from __future__ import annotations

from collections import Counter
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import DocSource, DocStatus, Document
from .classifier import CATEGORIES

MONTHS_FR = ["janv.", "fevr.", "mars", "avr.", "mai", "juin", "juil.", "aout", "sept.", "oct.", "nov.", "dec."]


def last_months(n: int = 12, today: date | None = None) -> list[tuple[int, int]]:
    today = today or date.today()
    out = []
    year, month = today.year, today.month
    for _ in range(n):
        out.append((year, month))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(out))


def _current(tenant_id: str):
    return Document.tenant_id == tenant_id, Document.superseded_by.is_(None)


def by_category(db: Session, tenant_id: str) -> list[dict]:
    """Documents par categorie (ordre decroissant), categories vides omises."""
    rows = dict(db.execute(select(Document.category, func.count()).where(*_current(tenant_id))
                           .group_by(Document.category)).all())
    out = [{"categorie": code, "libelle": cat.label, "nombre": rows.get(code, 0)}
           for code, cat in CATEGORIES.items() if rows.get(code)]
    unclassified = rows.get(None, 0)
    if unclassified:
        out.append({"categorie": None, "libelle": "En cours de classement", "nombre": unclassified})
    return sorted(out, key=lambda r: r["nombre"], reverse=True)


def by_status(db: Session, tenant_id: str) -> dict[str, int]:
    rows = dict(db.execute(select(Document.status, func.count()).where(*_current(tenant_id))
                           .group_by(Document.status)).all())
    return {s.value: int(rows.get(s.value, 0)) for s in DocStatus}


def by_origin(db: Session, tenant_id: str) -> dict:
    """Importes par l'entreprise / envoyes par l'agent de facturation (objets facture du bus du noyau)."""
    rows = dict(db.execute(select(Document.source, func.count()).where(*_current(tenant_id))
                           .group_by(Document.source)).all())
    sent = int(rows.get(DocSource.BUS.value, 0))
    return {"importes": int(sum(rows.values()) - sent), "agent_facturation": sent,
            "par_source": {k: int(v) for k, v in rows.items()}}


def monthly_series(db: Session, tenant_id: str, months: int = 12) -> dict:
    """Documents deposes par mois, separes selon leur origine."""
    keys = last_months(months)
    uploaded: Counter = Counter()
    sent: Counter = Counter()
    first = date(keys[0][0], keys[0][1], 1)
    rows = db.execute(select(Document.source, Document.created_at).where(*_current(tenant_id))).all()
    for source, created_at in rows:
        if created_at is None or created_at.date() < first:
            continue
        key = (created_at.year, created_at.month)
        (sent if source == DocSource.BUS.value else uploaded)[key] += 1
    return {
        "labels": [f"{MONTHS_FR[m - 1]} {str(y)[2:]}" for y, m in keys],
        "importes": [uploaded[k] for k in keys],
        "agent_facturation": [sent[k] for k in keys],
        "documents": [uploaded[k] + sent[k] for k in keys],
    }


def overview(db: Session, tenant_id: str, months: int = 12) -> dict:
    return {"par_categorie": by_category(db, tenant_id), "par_statut": by_status(db, tenant_id),
            "origine": by_origin(db, tenant_id), "mensuel": monthly_series(db, tenant_id, months)}
