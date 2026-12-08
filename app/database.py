"""
Connexion a la base de donnees propre a l'agent (jamais celle du noyau)
et mise a niveau automatique du schema (Alembic) au demarrage :

  * base vide            -> creation au dernier schema + marquage "head" ;
  * base v1 sans Alembic -> marquage "0001" puis migrations jusqu'a "head" ;
  * base deja suivie     -> migrations restantes.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings

log = logging.getLogger("docvault.database")
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


class Base(DeclarativeBase):
    pass


def _make_engine(url: str) -> Engine:
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, **kwargs)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

    return engine


engine = _make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _alembic_config(connection):
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["connection"] = connection
    return cfg


def init_db() -> None:
    from alembic import command

    from . import models  # noqa: F401  (enregistre les tables)

    sqlite = engine.url.get_backend_name() == "sqlite"
    with engine.connect() as connection:
        if sqlite:
            # SQLite : les migrations "batch" recreent les tables. Avec les cles etrangeres actives,
            # supprimer l'ancienne table `tenants` declencherait la suppression EN CASCADE des
            # documents et du journal. Elles sont donc desactivees le temps de la migration
            # (PRAGMA hors transaction), puis la coherence est verifiee.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()  # PRAGMA applique hors transaction (pysqlite n'ouvre BEGIN qu'avant un DML)
        with connection.begin():
            tables = set(inspect(connection).get_table_names())
            cfg = _alembic_config(connection)
            if "documents" not in tables:
                Base.metadata.create_all(bind=connection)
                command.stamp(cfg, "head")
                log.info("Base creee au schema courant")
            else:
                if "alembic_version" not in tables:
                    command.stamp(cfg, "0001")
                    log.info("Base v1 detectee : migration vers le schema courant")
                command.upgrade(cfg, "head")
        if sqlite:
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            if violations:
                raise RuntimeError(f"Migration : {len(violations)} violation(s) de cles etrangeres")
    _migrate_plaintext_keys()


def _migrate_plaintext_keys() -> None:
    """Chiffre les cles API stockees en clair par la v1 (empreinte + chiffrement, puis effacement)."""
    from .crypto import encrypt, hash_secret
    from .models import Tenant

    with SessionLocal() as db:
        legacy = db.query(Tenant).filter(Tenant.api_key.is_not(None), Tenant.api_key != "").all()
        for tenant in legacy:
            tenant.api_key_hash = hash_secret(tenant.api_key)
            tenant.api_key_enc = encrypt(tenant.api_key)
            tenant.api_key = None
        if legacy:
            db.commit()
            log.info("%d cle(s) API chiffree(s)", len(legacy))


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
