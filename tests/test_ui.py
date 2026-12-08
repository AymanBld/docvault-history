"""Interface web : connexion, pages, protection CSRF."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import INVOICE_TEXT, make_text_pdf


def test_login_page_has_no_api_key_field(client):
    page = client.get("/ui/connexion").text
    assert 'name="api_key"' not in page and "Clé API du tenant" not in page
    assert 'name="email"' in page and 'name="password"' in page


def test_login_redirects_and_pages_render(client, tenant, ui_login):
    doc = tenant.upload("f.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]

    with TestClient(app) as browser:
        assert browser.get("/ui", follow_redirects=False).headers["location"] == "/ui/connexion"
        r = ui_login(browser, tenant, password="faux")
        assert r.status_code == 401 and "incorrect" in r.text
        # L'ancienne connexion par cle API n'existe plus : le formulaire retombe sur la connexion du noyau
        r = browser.post("/ui/connexion", data={"mode": "cle", "api_key": tenant.key}, follow_redirects=False)
        assert r.status_code == 401
        r = ui_login(browser, tenant)
        assert r.status_code == 303 and r.headers["location"] == "/ui"

        for path in ["/ui", "/ui/importer", "/ui/documents", "/ui/documents?q=baraka&categorie=facture",
                     f"/ui/documents/{doc['id']}", "/ui/parametres"]:
            r = browser.get(path)
            assert r.status_code == 200, path
            assert "Content-Security-Policy" in r.headers
        for path in ["/ui/echeancier", "/ui/tiers", "/ui/comptabilite", "/ui/journal", "/ui/analyses"]:
            assert browser.get(path).status_code == 404, path
        dashboard = browser.get("/ui").text
        assert 'data-chart="columns"' in dashboard and "/ui/analyses" not in dashboard
        assert "FAC-2026-0145" in browser.get(f"/ui/documents/{doc['id']}").text
        assert "Mentions obligatoires" in browser.get(f"/ui/documents/{doc['id']}").text

        # Le cookie de session donne acces a l'API en lecture...
        assert browser.get("/api/v1/stats").json()["data"]["total"] == 1
        # ... mais les ecritures exigent l'en-tete anti-CSRF
        assert browser.put("/api/v1/settings", json={"seuil_confiance": 0.7}).status_code == 403
        r = browser.put("/api/v1/settings", json={"seuil_confiance": 0.7}, headers={"X-Requested-With": "DocVault"})
        assert r.status_code == 200

        browser.get("/ui/deconnexion")
        assert browser.get("/ui", follow_redirects=False).status_code == 303


def test_session_invalidated_after_deactivation(client, tenant, ui_login):
    with TestClient(app) as browser:
        ui_login(browser, tenant)
        assert browser.get("/ui").status_code == 200
        client.post("/tenant/deactivate", headers=tenant.headers)
        assert browser.get("/ui", follow_redirects=False).status_code == 303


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


def test_other_tenant_document_page_redirects(client, make_tenant, ui_login):
    a, b = make_tenant(), make_tenant()
    doc = a.upload("f.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]
    with TestClient(app) as browser:
        ui_login(browser, b)
        r = browser.get(f"/ui/documents/{doc['id']}", follow_redirects=False)
        assert r.status_code == 303


def test_root_redirects_to_ui(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/ui"
