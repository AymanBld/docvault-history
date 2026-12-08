"""Conformite au contrat d'integration du noyau (AGENT_INTEGRATION_CONTRACT)."""
from __future__ import annotations

from app.database import SessionLocal
from app.models import Document


def assert_envelope(body: dict, status: str = "ok"):
    assert set(body) == {"status", "data", "error"}
    assert body["status"] == status
    if status == "ok":
        assert body["error"] is None
    else:
        assert isinstance(body["error"], str) and body["error"]


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert_envelope(body)
    assert isinstance(body["data"]["uptime_seconds"], int)
    assert body["data"]["composants"]["ocr"]["ok"] is True


def test_config_schema_is_json_schema(client):
    body = client.get("/config-schema").json()
    assert_envelope(body)
    assert body["data"]["type"] == "object"
    assert "langues_ocr" in body["data"]["properties"]


def test_activate_requires_headers(client):
    r = client.post("/tenant/activate", json={"config": {}})
    assert r.status_code == 400
    assert_envelope(r.json(), "error")
    r = client.post("/tenant/activate", headers={"X-Tenant-Id": "t1"}, json={})
    assert r.status_code == 401
    assert_envelope(r.json(), "error")


def test_activate_status_and_config(client, make_tenant):
    t = make_tenant({"seuil_confiance": 0.8, "champ_inconnu": 1})
    body = client.get(f"/tenant/{t.id}/status").json()
    assert_envelope(body)
    assert body["data"]["state"] == "running"
    assert "documents" not in body["data"]  # statistiques reservees au detenteur de la cle
    body = client.get(f"/tenant/{t.id}/status", headers=t.headers).json()
    assert "documents" in body["data"]
    settings = client.get("/api/v1/settings", headers=t.headers).json()["data"]["valeurs"]
    assert settings["seuil_confiance"] == 0.8 and "champ_inconnu" not in settings


def test_activate_with_invalid_config_is_rejected(client):
    r = client.post("/tenant/activate", headers={"Authorization": "Bearer k", "X-Tenant-Id": "bad"},
                    json={"config": {"seuil_confiance": 5}})
    assert r.status_code == 422
    assert_envelope(r.json(), "error")


def test_status_unknown_tenant(client):
    body = client.get("/tenant/inconnu/status").json()
    assert_envelope(body)
    assert body["data"]["state"] == "inactive"


def test_reactivation_rotates_key(client, tenant):
    old_headers = dict(tenant.headers)
    new_key = "tak_nouvelle_cle"
    r = client.post("/tenant/activate", headers={"Authorization": f"Bearer {new_key}", "X-Tenant-Id": tenant.id}, json={})
    assert r.json()["data"]["activated"] is True
    assert client.get("/api/v1/stats", headers=old_headers).status_code == 403
    assert client.get("/api/v1/stats", headers={"Authorization": f"Bearer {new_key}", "X-Tenant-Id": tenant.id}).status_code == 200


def test_deactivate_purges_everything(client, tenant, invoice_pdf):
    doc = tenant.upload("facture.pdf", invoice_pdf).json()["data"]["acceptes"][0]
    detail = client.post(f"/api/v1/documents/{doc['id']}/archive", headers=tenant.headers).json()["data"]
    assert detail["statut"] == "archive"
    archive_path = detail["archive"]["chemin"]

    from app.services.storage import get_storage
    assert get_storage().exists(archive_path)

    r = client.post("/tenant/deactivate", headers=tenant.headers)
    body = r.json()
    assert_envelope(body)
    assert body["data"]["deactivated"] is True and body["data"]["data_purged"] is True
    assert body["data"]["documents_supprimes"] == 1

    with SessionLocal() as db:
        assert db.query(Document).filter_by(tenant_id=tenant.id).count() == 0
    assert not get_storage().exists(archive_path)
    assert client.get(f"/tenant/{tenant.id}/status").json()["data"]["state"] == "inactive"
    assert client.get("/api/v1/stats", headers=tenant.headers).status_code == 403


def test_deactivate_wrong_key_refused(client, tenant):
    r = client.post("/tenant/deactivate", headers={"Authorization": "Bearer mauvaise", "X-Tenant-Id": tenant.id})
    assert r.status_code == 403
    assert_envelope(r.json(), "error")
    assert client.get(f"/tenant/{tenant.id}/status").json()["data"]["state"] == "running"


def test_deactivate_is_idempotent(client):
    body = client.post("/tenant/deactivate", headers={"Authorization": "Bearer x", "X-Tenant-Id": "jamais-vu"}).json()
    assert_envelope(body)
    assert body["data"] == {"deactivated": True, "data_purged": True}


FACTURE = {
    "object_type": "facture", "external_id": "FAC-2027-0033", "version": 1,
    "payload": {"numero_facture": "FAC-2027-0033", "reference_commande": "CMD-2027-0001",
                "montant_total_ttc": 54.00, "statut_paiement": "en_attente", "champ_futur": "ignore"},
}


def test_exchange_notify_archives_invoice(client, tenant):
    r = client.post("/exchange/notify", headers=tenant.headers, json=FACTURE)
    body = r.json()
    assert_envelope(body)
    assert body["data"]["processed"] is True and body["data"]["action"] == "reception_bus"
    doc = tenant.get(body["data"]["document_id"])
    assert doc["statut"] == "archive" and doc["categorie"] == "facture" and doc["source"] == "bus"
    assert doc["metadonnees"]["numero"] == "FAC-2027-0033"
    assert doc["metadonnees"]["montant_ttc"] == 54.0
    assert "champ_futur" not in doc["metadonnees"]

    # La facture est retrouvable par son numero (critere de succes de la charte)
    found = client.get("/api/v1/documents", headers=tenant.headers, params={"numero": "FAC-2027-0033"}).json()["data"]
    assert found["total"] == 1

    # Rejeu de la meme version : idempotent
    again = client.post("/exchange/notify", headers=tenant.headers, json=FACTURE).json()["data"]
    assert again["action"] == "deja_a_jour" and again["document_id"] == doc["id"]

    # Nouvelle version : mise a jour du statut de paiement
    v2 = {**FACTURE, "version": 2, "payload": {**FACTURE["payload"], "statut_paiement": "payee"}}
    updated = client.post("/exchange/notify", headers=tenant.headers, json=v2).json()["data"]
    assert updated["action"] == "mise_a_jour_bus" and updated["document_id"] == doc["id"]
    detail = tenant.get(doc["id"])
    assert detail["metadonnees"]["statut_paiement"] == "payee" and detail["version_bus"] == 2
    assert client.get(f"/api/v1/documents/{doc['id']}/integrity", headers=tenant.headers).json()["data"]["integre"]


def test_exchange_notify_ignores_other_types(client, tenant):
    body = client.post("/exchange/notify", headers=tenant.headers,
                       json={"object_type": "stock_level", "external_id": "SKU-1", "version": 1, "payload": {}}).json()
    assert_envelope(body)
    assert body["data"]["processed"] is False


def test_exchange_notify_requires_valid_key(client, tenant):
    r = client.post("/exchange/notify", headers={"Authorization": "Bearer faux", "X-Tenant-Id": tenant.id}, json=FACTURE)
    assert r.status_code == 403
    assert_envelope(r.json(), "error")


def test_errors_use_envelope(client, tenant):
    r = client.get("/api/v1/inexistant", headers=tenant.headers)
    assert r.status_code == 404
    assert_envelope(r.json(), "error")
    r = client.get("/api/v1/documents", headers=tenant.headers, params={"page": 0})
    assert r.status_code == 422
    assert_envelope(r.json(), "error")
    r = client.get("/api/v1/documents/doc-inconnu", headers=tenant.headers)
    assert r.status_code == 404
    assert_envelope(r.json(), "error")
