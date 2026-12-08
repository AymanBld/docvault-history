"""Environnement Alembic : la connexion est fournie par app.database (voir run_migrations)."""
from __future__ import annotations

from alembic import context

from app.database import Base
from app import models  # noqa: F401  (enregistre les tables)

target_metadata = Base.metadata
connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
