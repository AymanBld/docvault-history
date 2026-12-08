"""Migration d'une base v1 (DocVault 1.0) vers le schema courant : aucune donnee ne doit etre perdue."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

V1_SCHEMA = """
CREATE TABLE tenants (id VARCHAR(64) PRIMARY KEY, api_key VARCHAR(255) NOT NULL, config JSON, state VARCHAR(16),
  activated_at DATETIME, updated_at DATETIME);
CREATE INDEX ix_tenants_api_key ON tenants (api_key);
CREATE TABLE documents (id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  reference VARCHAR(32) NOT NULL, filename VARCHAR(255) NOT NULL, mime_type VARCHAR(100), size_bytes INTEGER,
  sha256 VARCHAR(64) NOT NULL, page_count INTEGER, source VARCHAR(16), external_ref VARCHAR(128), bus_version INTEGER,
  status VARCHAR(16), category VARCHAR(32), subcategory VARCHAR(64), confidence FLOAT, classification_details JSON,
  ocr_method VARCHAR(16), ocr_confidence FLOAT, ocr_langs VARCHAR(32), ocr_text TEXT, fields JSON, checks JSON,
  search_text TEXT, error TEXT, doc_number VARCHAR(64), doc_date DATE, counterparty VARCHAR(255), amount_ttc NUMERIC(16,2),
  nif VARCHAR(32), expiry_date DATE, storage_backend VARCHAR(16), storage_path VARCHAR(512), ocr_pdf_path VARCHAR(512),
  related_document_id VARCHAR(36), created_at DATETIME, updated_at DATETIME, archived_at DATETIME, validated_by VARCHAR(32),
  CONSTRAINT uq_document_tenant_sha256 UNIQUE (tenant_id, sha256),
  CONSTRAINT uq_document_tenant_source_ref UNIQUE (tenant_id, source, external_ref));
CREATE TABLE audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  document_id VARCHAR(36), action VARCHAR(48) NOT NULL, actor VARCHAR(32), details JSON, created_at DATETIME);
CREATE TABLE counters (tenant_id VARCHAR(64) NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, year INTEGER NOT NULL,
  value INTEGER, PRIMARY KEY (tenant_id, year));
INSERT INTO tenants VALUES ('t1', 'tak_v1_cle', '{}', 'running', '2026-11-22 10:00:00', '2026-11-22 10:00:00');
INSERT INTO documents (id, tenant_id, reference, filename, sha256, status, category, fields, created_at)
  VALUES ('d1', 't1', 'ARV-2026-000001', 'f.pdf', 'abc', 'archive', 'facture', '{"numero": "F-1"}', '2026-11-22 10:00:00'),
         ('d2', 't1', 'ARV-2026-000002', 'g.pdf', 'def', 'a_valider', 'contrat', '{}', '2026-11-22 10:00:00');
INSERT INTO audit_logs (tenant_id, document_id, action, actor, details, created_at)
  VALUES ('t1', 'd1', 'depot', 'api', '{}', '2026-11-22 10:00:00'),
         ('t1', 'd2', 'alerte', 'systeme', '{"type": "contrat_expire"}', '2026-11-22 10:00:00');
INSERT INTO counters VALUES ('t1', 2026, 2);
"""


def test_v1_database_is_migrated_without_data_loss(tmp_path: Path):
    db_path = tmp_path / "v1.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(V1_SCHEMA)
    # Processus separe : l'application lit sa configuration (DATABASE_URL) a l'import.
    script = textwrap.dedent(f"""
        import os, sqlite3
        os.environ.update(DATABASE_URL="sqlite:///{db_path}", DATA_DIR="{tmp_path}", SCHEDULER_ENABLED="false")
        from app.database import init_db
        init_db()
        init_db()  # idempotent
        db = sqlite3.connect("{db_path}")
        print(db.execute("select count(*) from documents").fetchone()[0],
              db.execute("select count(*) from sqlite_master where name in ('audit_logs', 'suppliers')").fetchone()[0],
              db.execute("select alerts_sent from documents where id = 'd2'").fetchone()[0].replace(" ", ""),
              db.execute("select count(*) from counters").fetchone()[0],
              db.execute("select api_key is null and length(api_key_hash) = 64 from tenants").fetchone()[0],
              db.execute("select version_num from alembic_version").fetchone()[0],
              db.execute("select metadata_history from documents where id = 'd1'").fetchone()[0])
    """)
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                            cwd=Path(__file__).resolve().parent.parent, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.split() == ["2", "0", '["contrat_expire"]', "1", "1", "0006", "[]"]


def test_enrichment_only_adds_missing_fields(client, tenant, invoice_pdf):
    from app.database import SessionLocal
    from app.models import Document

    doc = tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]
    with SessionLocal() as db:  # simule un document v1 : peu de metadonnees, une valeur corrigee a la main
        row = db.get(Document, doc["id"])
        row.fields = {"numero": "FAC-CORRIGE", "montant_ttc": 202300.0}
        sha = row.sha256
        db.commit()
    r = client.post("/api/v1/maintenance/enrich", headers=tenant.headers).json()["data"]
    assert r["documents"] == 1 and r["champs"] >= 10
    detail = tenant.get(doc["id"])
    assert detail["metadonnees"]["numero"] == "FAC-CORRIGE"  # valeur existante conservee
    assert detail["metadonnees"]["nif_emetteur"] == "001916012345678" and detail["sha256"] == sha
    assert client.post("/api/v1/maintenance/enrich", headers=tenant.headers).json()["data"]["champs"] == 0
