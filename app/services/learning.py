"""
Apprentissage a partir des corrections (par entreprise).

Classifieur bayesien naif (modele de Bernoulli sur la presence des mots),
entraine UNIQUEMENT sur les documents valides ou corriges par un humain.
Il complete le classifieur a regles :
  * s'il est sur de lui (>= 80 %) alors que les regles hesitent, il l'emporte ;
  * s'il confirme les regles, la confiance est renforcee.
Les statistiques sont propres a chaque tenant (aucun partage entre entreprises)
et sont supprimees avec lui lors de la desactivation.
"""
from __future__ import annotations

import math
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import ClassifierStat
from .text_utils import normalize

MIN_DOCUMENTS = 6
MAX_TOKENS_PER_DOC = 400
MAX_VOCAB = 4000


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z]{3,}|[؀-ۿ]{3,}", normalize(text))
    return set(list(dict.fromkeys(words))[:MAX_TOKENS_PER_DOC])


def learn(db: Session, tenant_id: str, category: str, text: str) -> None:
    if not text or not category:
        return
    stat = db.get(ClassifierStat, (tenant_id, category))
    if stat is None:
        stat = ClassifierStat(tenant_id=tenant_id, category=category, doc_count=0, token_counts={}, total_tokens=0)
        db.add(stat)
    counts = dict(stat.token_counts or {})
    doc_tokens = tokens(text)
    for token in doc_tokens:
        counts[token] = counts.get(token, 0) + 1
    if len(counts) > MAX_VOCAB:
        counts = dict(sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:MAX_VOCAB])
    stat.token_counts = counts
    stat.doc_count = (stat.doc_count or 0) + 1
    stat.total_tokens = (stat.total_tokens or 0) + len(doc_tokens)
    db.flush()


def predict(db: Session, tenant_id: str, text: str) -> tuple[str, float] | None:
    stats = list(db.execute(select(ClassifierStat).where(ClassifierStat.tenant_id == tenant_id)).scalars())
    total_docs = sum(s.doc_count for s in stats)
    if len(stats) < 2 or total_docs < MIN_DOCUMENTS:
        return None
    doc_tokens = tokens(text)
    if not doc_tokens:
        return None
    scores: dict[str, float] = {}
    for stat in stats:
        n = stat.doc_count
        counts = stat.token_counts or {}
        score = math.log((n + 1) / (total_docs + len(stats)))
        for token in doc_tokens:
            p = (counts.get(token, 0) + 1) / (n + 2)  # lissage de Laplace
            score += math.log(p)
        scores[stat.category] = score
    best = max(scores, key=scores.get)
    peak = scores[best]
    norm = sum(math.exp(s - peak) for s in scores.values())
    return best, round(1 / norm, 3)


def forget_tenant(db: Session, tenant_id: str) -> None:
    db.query(ClassifierStat).filter(ClassifierStat.tenant_id == tenant_id).delete(synchronize_session=False)
