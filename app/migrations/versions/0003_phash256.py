"""Empreinte perceptuelle 256 bits (doublons probables plus fiables).

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.alter_column("phash", existing_type=sa.String(16), type_=sa.String(64), existing_nullable=True)
    # Les anciennes empreintes 64 bits sont incomparables avec le nouveau format : on les efface.
    op.execute("UPDATE documents SET phash = NULL WHERE length(phash) = 16")


def downgrade() -> None:
    pass
