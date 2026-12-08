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
