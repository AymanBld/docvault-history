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
