"""Simplification : suppression du journal d'audit, des fiches tiers, des echeances et du suivi des paiements.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "audit_logs" in tables:
        op.drop_table("audit_logs")
    if "suppliers" in tables:
        op.drop_table("suppliers")
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("due_date")
        batch.drop_column("payment_status")


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("due_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("payment_status", sa.String(16), nullable=True))
