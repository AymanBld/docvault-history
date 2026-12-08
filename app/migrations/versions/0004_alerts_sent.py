"""Alertes deja envoyees memorisees sur le document (`documents.alerts_sent`).

Auparavant, l'anti-doublon des alertes relisait le journal d'audit. Les alertes deja envoyees y sont
recopiees, pour qu'aucune ne soit renvoyee.

Revision ID: 0004
Revises: 0003
"""
import json

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("alerts_sent", sa.JSON(), nullable=True))

    if "audit_logs" not in set(sa.inspect(bind).get_table_names()):
        return
    sent: dict[str, set[str]] = {}
    rows = bind.execute(sa.text(
        "SELECT document_id, details FROM audit_logs WHERE action = 'alerte' AND document_id IS NOT NULL"))
    for document_id, details in rows:
        if isinstance(details, str):
            try:
                details = json.loads(details)
            except ValueError:
                details = {}
        kind = (details or {}).get("type")
        if kind:
            sent.setdefault(document_id, set()).add(kind)
    for document_id, kinds in sent.items():
        bind.execute(sa.text("UPDATE documents SET alerts_sent = :v WHERE id = :id"),
                     {"v": json.dumps(sorted(kinds)), "id": document_id})


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("alerts_sent")
