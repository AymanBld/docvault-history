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




def test_activate_with_invalid_config_is_rejected(client):
    r = client.post("/tenant/activate", headers={"Authorization": "Bearer k", "X-Tenant-Id": "bad"},
                    json={"config": {"seuil_confiance": 5}})
    assert r.status_code == 422
    assert_envelope(r.json(), "error")


def test_status_unknown_tenant(client):
    body = client.get("/tenant/inconnu/status").json()
    assert_envelope(body)
    assert body["data"]["state"] == "inactive"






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
