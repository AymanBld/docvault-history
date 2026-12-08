"""Traitement des documents et conservation des octets d'origine."""
from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.envelope import AgentError
from app.models import Tenant
from app.services import jobs, pipeline
from tests.conftest import CONTRACT_TEXT, INVOICE_TEXT, make_scanned_pdf, make_text_pdf


@pytest.fixture
def staged_documents(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'staging.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    settings = replace(pipeline.get_settings(), staging_dir=tmp_path / "files", process_inline=True)
    for module in (pipeline, jobs):
        monkeypatch.setattr(module, "SessionLocal", sessions)
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    with sessions() as db:
        tenant = Tenant(id="test-company", config={})
        db.add(tenant)
        db.commit()
        yield db, tenant
    engine.dispose()


def test_queue_recovers_staged_original(staged_documents):
    db, tenant = staged_documents
    content = make_text_pdf(INVOICE_TEXT)
    document = pipeline.ingest_upload(db, tenant, "../facture.pdf", content, "application/pdf", "test")
    assert document.filename == "facture.pdf"
    assert document.status == "en_traitement"
    assert pipeline.read_file(document) == content
    assert jobs.recover() == 1
    db.refresh(document)
    assert document.status == "a_valider"
    assert document.page_count == 1


def test_reject_invalid_and_duplicate_uploads(staged_documents):
    db, tenant = staged_documents
    for content, status in ((b"", 400), (b"not a PDF", 415)):
        with pytest.raises(AgentError) as invalid:
            pipeline.ingest_upload(db, tenant, "facture.pdf", content, "application/pdf", "test")
        assert invalid.value.status_code == status
    content = make_text_pdf(INVOICE_TEXT)
    first = pipeline.ingest_upload(db, tenant, "facture.pdf", content, "application/pdf", "test")
    with pytest.raises(AgentError) as duplicate:
        pipeline.ingest_upload(db, tenant, "copie.pdf", content, "application/pdf", "test")
    assert duplicate.value.status_code == 409
    assert duplicate.value.data["document_id"] == first.id


def test_recognizes_native_text_and_falls_back_to_ocr(staged_documents, monkeypatch):
    from app.services import ocr

    db, tenant = staged_documents
    native = pipeline.ingest_upload(db, tenant, "facture.pdf", make_text_pdf(INVOICE_TEXT), "application/pdf", "test")
    assert pipeline.process_document(db, tenant.id, native.id).ocr_method == "natif"
    assert "FAC-2026-0145" in native.ocr_text
    monkeypatch.setattr(ocr, "ocr_page_image", lambda raw, _: (CONTRACT_TEXT, 91.0, "fixture", 0.0, raw))
    monkeypatch.setattr(ocr.pytesseract, "image_to_pdf_or_hocr", lambda *_, **__: make_text_pdf(CONTRACT_TEXT))
    scanned = pipeline.ingest_upload(db, tenant, "contrat.pdf", make_scanned_pdf(CONTRACT_TEXT), "application/pdf", "test")
    assert pipeline.process_document(db, tenant.id, scanned.id).ocr_method == "ocr"
    assert "BENALI" in scanned.ocr_text


def test_reprocess_image_upload(staged_documents, monkeypatch):
    from io import BytesIO

    from PIL import Image

    from app.services import ocr

    db, tenant = staged_documents
    image = BytesIO()
    Image.new("RGB", (800, 1000), "white").save(image, "PNG")
    monkeypatch.setattr(ocr, "ocr_page_image", lambda raw, _: (INVOICE_TEXT, 95.0, "fixture", 0.0, raw))
    monkeypatch.setattr(ocr.pytesseract, "image_to_pdf_or_hocr", lambda *_, **__: make_text_pdf(INVOICE_TEXT))
    document = pipeline.ingest_upload(db, tenant, "facture.png", image.getvalue(), "image/png", "test")
    jobs.submit(tenant.id, document.id)
    db.refresh(document)
    assert document.ocr_method == "ocr"
    assert pipeline.read_file(document, version="ocr").startswith(b"%PDF")
    assert pipeline.reset_for_reprocess(db, document, "test").status == "en_traitement"
    assert jobs.recover() == 1
    db.refresh(document)
    assert document.status == "a_valider"


def test_archives_original_and_verifies_integrity(staged_documents, tmp_path, monkeypatch):
    from app.services.storage import LocalStorage

    db, tenant = staged_documents
    storage = LocalStorage(tmp_path / "archive")
    monkeypatch.setattr(pipeline, "get_storage", lambda: storage)
    content = make_text_pdf(INVOICE_TEXT)
    document = pipeline.ingest_upload(db, tenant, "facture.pdf", content, "application/pdf", "test")
    pipeline.process_document(db, tenant.id, document.id)
    assert document.fields["numero"] == "FAC-2026-0145"
    assert document.checks["blocking"] == []
    pipeline.validate_and_archive(db, document, "test")
    assert document.status == "archive"
    assert pipeline.read_file(document) == content
    assert pipeline.verify_integrity(db, document, "test")["integre"]
    assert not pipeline.staging_path(document).exists()


def test_learns_from_validation_and_flags_repeat_invoice(staged_documents, tmp_path, monkeypatch):
    from app.models import ClassifierStat
    from app.services.storage import LocalStorage

    db, tenant = staged_documents
    storage = LocalStorage(tmp_path / "archive")
    monkeypatch.setattr(pipeline, "get_storage", lambda: storage)
    first = pipeline.ingest_upload(db, tenant, "facture.pdf", make_text_pdf(INVOICE_TEXT), "application/pdf", "test")
    pipeline.process_document(db, tenant.id, first.id)
    pipeline.validate_and_archive(db, first, "test")
    assert db.get(ClassifierStat, (tenant.id, "facture")).doc_count == 1

    new_pdf = make_text_pdf(INVOICE_TEXT + "\nOriginal signe")
    another = pipeline.ingest_upload(db, tenant, "rescan.pdf", new_pdf, "application/pdf", "test")
    pipeline.process_document(db, tenant.id, another.id)
    assert another.duplicate_of == first.id
    assert another.status == "a_valider"


def test_detects_and_splits_multi_document_pdf(staged_documents):
    import pymupdf as fitz

    db, tenant = staged_documents
    with fitz.open() as combined:
        for text in (INVOICE_TEXT, CONTRACT_TEXT):
            with fitz.open(stream=make_text_pdf(text), filetype="pdf") as part:
                combined.insert_pdf(part)
        content = combined.tobytes()
    document = pipeline.ingest_upload(db, tenant, "lot.pdf", content, "application/pdf", "test")
    pipeline.process_document(db, tenant.id, document.id)
    segments = document.classification_details["scission"]
    assert [segment["categorie"] for segment in segments] == ["facture", "contrat"]
    split = pipeline.split_document(db, tenant, document, "test")
    assert [part.source for part in split] == ["scission", "scission"]
    assert db.get(type(document), document.id) is None
