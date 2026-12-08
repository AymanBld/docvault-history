"""Isolation stricte entre tenants (contrat section 7, charte risque R3)."""
from __future__ import annotations

from tests.conftest import INVOICE_TEXT, make_text_pdf


def test_two_tenants_never_see_each_other(client, make_tenant):
    a, b = make_tenant(), make_tenant()
    doc_a = a.upload("a.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]

    # Meme fichier accepte chez B : la deduplication est par tenant.
    assert b.upload("a.pdf", make_text_pdf(INVOICE_TEXT)).status_code == 200

    list_b = client.get("/api/v1/documents", headers=b.headers).json()["data"]
    assert doc_a["id"] not in {d["id"] for d in list_b["items"]}

    for method, path in [
        ("GET", f"/api/v1/documents/{doc_a['id']}"),
        ("GET", f"/api/v1/documents/{doc_a['id']}/file"),
        ("GET", f"/api/v1/documents/{doc_a['id']}/integrity"),
        ("GET", f"/api/v1/documents/{doc_a['id']}/history"),
        ("PATCH", f"/api/v1/documents/{doc_a['id']}"),
        ("DELETE", f"/api/v1/documents/{doc_a['id']}"),
        ("POST", f"/api/v1/documents/{doc_a['id']}/archive"),
    ]:
        r = client.request(method, path, headers=b.headers, json={} if method == "PATCH" else None)
        assert r.status_code == 404, (method, path, r.status_code)

    assert client.get("/api/v1/stats", headers=b.headers).json()["data"]["total"] == 1
    assert client.get(f"/api/v1/documents/{doc_a['id']}", headers=a.headers).status_code == 200


def test_key_of_tenant_a_cannot_impersonate_b(client, make_tenant):
    a, b = make_tenant(), make_tenant()
    forged = {"Authorization": f"Bearer {a.key}", "X-Tenant-Id": b.id}
    assert client.get("/api/v1/documents", headers=forged).status_code == 403
    assert client.post("/tenant/deactivate", headers=forged).status_code == 403


def test_archive_paths_are_separated_by_tenant(make_tenant):
    auto_archive = {"archivage_automatique": True}
    a, b = make_tenant(auto_archive), make_tenant(auto_archive)
    pa = a.get(a.upload("f.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]["id"])["archive"]["chemin"]
    pb = b.get(b.upload("f.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]["id"])["archive"]["chemin"]
    assert pa.startswith(f"{a.id}/") and pb.startswith(f"{b.id}/")


def test_missing_auth(client):
    assert client.get("/api/v1/documents").status_code == 401
    assert client.get("/api/v1/documents", headers={"X-Tenant-Id": "x"}).status_code == 401
