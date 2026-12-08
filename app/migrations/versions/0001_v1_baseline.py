"""Schema v1 (DocVault 1.0) : point de depart des bases creees avant Alembic.

Revision ID: 0001
"""
revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Les tables v1 (tenants, documents, audit_logs, counters) existent deja :
    # cette revision sert uniquement de reference pour les migrations suivantes.
    pass


def downgrade() -> None:
    pass
