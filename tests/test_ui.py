"""Interface web : connexion, pages, protection CSRF."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import INVOICE_TEXT, make_text_pdf



def test_login_page_has_no_api_key_field(client):
    page = client.get("/ui/connexion").text
    assert 'name="api_key"' not in page and "Clé API du tenant" not in page
    assert 'name="email"' in page and 'name="password"' in page


def test_root_redirects_to_ui(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui"


def test_other_tenant_document_page_redirects(client, make_tenant, ui_login):
    a, b = make_tenant(), make_tenant()
    doc = a.upload("f.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]
    with TestClient(app) as browser:
        ui_login(browser, b)
        r = browser.get(f"/ui/documents/{doc['id']}", follow_redirects=False)
        assert r.status_code == 303


def test_archived_document_offers_metadata_edit_and_displays_history(client, tenant, ui_login, invoice_pdf):
    doc = tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]
    path = f"/api/v1/documents/{doc['id']}"
    assert client.post(f"{path}/archive", headers=tenant.headers).status_code == 200
    with TestClient(app) as browser:
        ui_login(browser, tenant)
        page = browser.get(f"/ui/documents/{doc['id']}").text
        assert "Fichier en lecture seule" in page and "Corriger les métadonnées" in page
        assert 'data-action="reprocess"' not in page
        correction = browser.patch(path, json={"metadonnees": {"numero": "FAC-REVUE"}},
                                   headers={"X-Requested-With": "DocVault"})
        assert correction.status_code == 200, correction.text
        assert correction.json()["data"]["historique_metadonnees"][0]["acteur"] != "utilisateur"
        page = browser.get(f"/ui/documents/{doc['id']}").text
        assert "Historique des corrections" in page
        assert '<small>Avant</small><span dir="auto">FAC-2026-0145</span>' in page
        assert '<small>Après</small><span dir="auto">FAC-REVUE</span>' in page
