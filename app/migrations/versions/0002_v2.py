"""Schema v2 : cles chiffrees, cycle de vie des documents, audit chaine, nouvelles tables.

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NEW_TABLES = ("comments", "share_links", "suppliers", "bus_objects", "classifier_stats")


def upgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.alter_column("api_key", existing_type=sa.String(255), nullable=True)
        batch.add_column(sa.Column("api_key_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("api_key_enc", sa.Text(), nullable=True))
        batch.add_column(sa.Column("secrets_enc", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("last_scheduler_run", sa.DateTime(), nullable=True))
        batch.create_index("ix_tenants_api_key_hash", ["api_key_hash"])

    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("language", sa.String(8), nullable=True))
        batch.add_column(sa.Column("processing_started_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("due_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("direction", sa.String(8), nullable=True))
        batch.add_column(sa.Column("parent_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(sa.Column("superseded_by", sa.String(36), nullable=True))
        batch.add_column(sa.Column("tags", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("workflow_status", sa.String(16), nullable=True))
        batch.add_column(sa.Column("payment_status", sa.String(16), nullable=True))
        batch.add_column(sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("retention_until", sa.Date(), nullable=True))
        batch.add_column(sa.Column("phash", sa.String(16), nullable=True))
        batch.add_column(sa.Column("duplicate_of", sa.String(36), nullable=True))
        batch.create_unique_constraint("uq_document_tenant_reference", ["tenant_id", "reference"])
        batch.create_index("ix_documents_parent_id", ["parent_id"])

    with op.batch_alter_table("audit_logs") as batch:
        batch.add_column(sa.Column("prev_hash", sa.String(64), nullable=True))
        batch.add_column(sa.Column("hash", sa.String(64), nullable=True))

    # Tables nouvelles en v2 : creees a partir de leur definition (app/models.py).
    from app.database import Base
    from app import models  # noqa: F401

    bind = op.get_bind()
    for name in NEW_TABLES:
        if name in Base.metadata.tables:  # "suppliers" n'existe plus dans le schema courant (voir 0004)
            Base.metadata.tables[name].create(bind, checkfirst=True)


def downgrade() -> None:
    for name in reversed(NEW_TABLES):
        op.drop_table(name, if_exists=True)
