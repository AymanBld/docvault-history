"""Pipeline complet : depot -> OCR -> classification -> extraction -> archivage -> recherche."""
from __future__ import annotations

from app.services.storage import get_storage
from tests.conftest import INVOICE_TEXT, make_scanned_pdf, make_text_pdf


def test_native_invoice_is_classified_extracted_and_archived(make_tenant, invoice_pdf):
    tenant = make_tenant({"archivage_automatique": True})
    r = tenant.upload("scan_001.pdf", invoice_pdf)
    assert r.status_code == 200, r.text
    doc = tenant.get(r.json()["data"]["acceptes"][0]["id"])

    assert doc["categorie"] == "facture"
    assert doc["confiance"] >= 0.8
    assert doc["ocr"]["methode"] == "natif"
    m = doc["metadonnees"]
    assert m["numero"] == "FAC-2026-0145"
    assert m["nif_emetteur"] == "001916012345678"
    assert m["nis_emetteur"] == "001916010012345"
    assert m["rc_emetteur"] == "16/00-0123456B19"
    assert m["article_imposition"] == "16012345678"
    assert (m["montant_ht"], m["montant_tva"], m["montant_ttc"], m["taux_tva"]) == (170000.0, 32300.0, 202300.0, 19.0)
    assert m["date_document"] == "2026-03-12"
    assert doc["controles"]["score"] == 1.0
    assert doc["controles"]["blocking"] == []
    assert doc["statut"] == "archive" and doc["archive"]["valide_par"] == "auto"
    assert "/Factures/2026/03/" in doc["archive"]["chemin"]
    assert get_storage().exists(doc["archive"]["chemin"])


def test_scanned_contract_goes_through_tesseract(make_tenant, contract_scan):
    tenant = make_tenant({"archivage_automatique": True})
    r = tenant.upload("contrat.pdf", contract_scan)
    doc = tenant.get(r.json()["data"]["acceptes"][0]["id"])
    assert doc["ocr"]["methode"] == "ocr"
    assert doc["ocr"]["confiance"] and doc["ocr"]["confiance"] > 50
    assert "BENALI" in doc["ocr"]["texte"]
    assert doc["categorie"] == "contrat"
    assert doc["sous_categorie"] == "contrat_travail_cdd"
    assert doc["metadonnees"].get("date_debut") == "2026-02-01"
    assert doc["metadonnees"].get("date_fin") == "2027-01-31"
    assert doc["ocr"]["version_cherchable"] is True


def test_image_upload_is_supported(tenant):
    import pymupdf as fitz

    page = fitz.open(stream=make_text_pdf("BON DE LIVRAISON N BL-2026-889\nQuantite livree : 10\nRecu conforme", 14), filetype="pdf")[0]
    png = page.get_pixmap(dpi=200).tobytes("png")
    r = tenant.upload("bl.png", png, "image/png")
    doc = tenant.get(r.json()["data"]["acceptes"][0]["id"])
    assert doc["type_mime"] == "image/png"
    assert doc["categorie"] == "bon_livraison"


def test_duplicate_is_rejected(tenant, invoice_pdf):
    first = tenant.upload("a.pdf", invoice_pdf).json()["data"]["acceptes"][0]
    r = tenant.upload("b.pdf", invoice_pdf)
    assert r.status_code == 400
    body = r.json()
    assert body["status"] == "error"
    assert body["data"]["refuses"][0]["document_id"] == first["id"]


def test_unsupported_and_empty_files(tenant):
    r = tenant.upload("note.txt", b"hello", "text/plain")
    assert r.status_code == 400 and "format" in r.json()["error"]
    r = tenant.upload("vide.pdf", b"", "application/pdf")
    assert r.status_code == 400


def test_corrupted_pdf_is_flagged_as_error(tenant):
    r = tenant.upload("casse.pdf", b"%PDF-1.4 corrompu")
    doc = tenant.get(r.json()["data"]["acceptes"][0]["id"])
    assert doc["statut"] == "erreur" and doc["erreur"]


def test_low_confidence_requires_human_validation(client, make_tenant):
    t = make_tenant({"archivage_automatique": True, "seuil_confiance": 0.99})
    pdf = make_text_pdf("Facture\nMontant 1200 DA\nSARL ALPHA")
    doc = t.get(t.upload("doc.pdf", pdf).json()["data"]["acceptes"][0]["id"])
    assert doc["statut"] == "a_valider"

    # Correction humaine puis validation
    r = client.patch(f"/api/v1/documents/{doc['id']}", headers=t.headers,
                     json={"metadonnees": {"numero": "F-77", "montant_ttc": "1 200,00"}})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["metadonnees"]["numero"] == "F-77" and data["metadonnees"]["montant_ttc"] == 1200.0
    r = client.post(f"/api/v1/documents/{doc['id']}/archive", headers=t.headers)
    assert r.json()["data"]["statut"] == "archive"
    assert r.json()["data"]["archive"]["valide_par"] == "utilisateur"

    assert t.get(doc["id"])["metadonnees"]["numero"] == "F-77"
    # Le journal d'audit a ete retire : plus de route d'historique
    assert client.get(f"/api/v1/documents/{doc['id']}/history", headers=t.headers).status_code == 404


def test_reclassification_reextracts_fields(client, make_tenant):
    t = make_tenant({"archivage_automatique": False})
    doc = t.get(t.upload("x.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]["id"])
    assert doc["statut"] == "a_valider"
    r = client.patch(f"/api/v1/documents/{doc['id']}", headers=t.headers, json={"categorie": "devis_proforma"})
    data = r.json()["data"]
    assert data["categorie"] == "devis_proforma" and data["confiance"] == 1.0
    assert data["controles"]["applicable"] is False


def test_archived_metadata_correction_preserves_original_and_records_history(client, tenant, make_tenant, invoice_pdf):
    doc = tenant.get(tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]["id"])
    assert doc["statut"] == "a_valider" and doc["controles"]["blocking"] == []
    url = f"/api/v1/documents/{doc['id']}"
    archive = client.post(f"{url}/archive", headers=tenant.headers).json()["data"]
    archive_path = archive["archive"]["chemin"]
    sidecar_path = archive_path.rsplit("/", 1)[0] + f"/{archive['reference']}.metadata.json"
    sidecar = get_storage().get(sidecar_path)
    correction = {"metadonnees": {"numero": "FAC-CORRIGEE", "montant_en_lettres": "Deux cent mille dinars"}}
    assert client.patch(url, headers=make_tenant().headers, json=correction).status_code == 404
    r = client.patch(url, headers=tenant.headers, json=correction)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["statut"] == "archive" and data["archive"] == archive["archive"]
    assert data["sha256"] == archive["sha256"]
    assert data["metadonnees"]["numero"] == "FAC-CORRIGEE"
    assert data["metadonnees"]["montant_en_lettres"] == "Deux cent mille dinars"
    history = data["historique_metadonnees"]
    assert len(history) == 1 and history[0]["acteur"] and history[0]["date"]
    assert history[0]["champs"]["numero"] == {"avant": "FAC-2026-0145", "apres": "FAC-CORRIGEE"}
    assert client.patch(url, headers=tenant.headers, json=correction).json()["data"]["historique_metadonnees"] == history
    matches = client.get("/api/v1/documents", params={"numero": "FAC-CORRIGEE"}, headers=tenant.headers).json()["data"]
    assert [item["id"] for item in matches["items"]] == [data["id"]]
    assert client.get(f"{url}/file", headers=tenant.headers).content == invoice_pdf
    assert get_storage().get(sidecar_path) == sidecar
    assert client.patch(url, headers=tenant.headers, json={"categorie": "contrat"}).status_code == 409
    assert client.delete(url, headers=tenant.headers).status_code == 409
    assert client.post(f"{url}/reprocess", headers=tenant.headers).status_code == 409


def test_download_and_integrity_detects_tampering(client, make_tenant, invoice_pdf):
    tenant = make_tenant({"archivage_automatique": True})
    doc = tenant.get(tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]["id"])
    r = client.get(f"/api/v1/documents/{doc['id']}/file", headers=tenant.headers)
    assert r.status_code == 200 and r.content == invoice_pdf
    assert r.headers["x-integrity"] == "verified"

    ok = client.get(f"/api/v1/documents/{doc['id']}/integrity", headers=tenant.headers).json()["data"]
    assert ok["integre"] is True

    get_storage().put(doc["archive"]["chemin"], b"%PDF-1.4 falsifie")
    ko = client.get(f"/api/v1/documents/{doc['id']}/integrity", headers=tenant.headers).json()["data"]
    assert ko["integre"] is False
    r = client.get(f"/api/v1/documents/{doc['id']}/file", headers=tenant.headers)
    assert r.status_code == 500 and r.json()["status"] == "error"


def test_delete_pending_document(client, make_tenant):
    t = make_tenant({"archivage_automatique": False})
    doc = t.upload("x.pdf", make_text_pdf(INVOICE_TEXT)).json()["data"]["acceptes"][0]
    assert client.delete(f"/api/v1/documents/{doc['id']}", headers=t.headers).json()["data"]["supprime"] is True
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=t.headers).status_code == 404


def test_multicriteria_search(client, tenant, invoice_pdf, contract_scan):
    tenant.upload("facture.pdf", invoice_pdf)
    tenant.upload("contrat.pdf", contract_scan)
    search = lambda **p: client.get("/api/v1/documents", headers=tenant.headers, params=p).json()["data"]

    assert search()["total"] == 2
    assert search(categorie="facture")["total"] == 1
    assert search(q="baraka")["total"] == 1
    assert search(q="benali technicien")["total"] == 1
    assert search(nif="0019 1601 2345 678")["total"] == 1
    assert search(montant_min=200000, montant_max=210000)["total"] == 1
    assert search(date_min="2026-03-01", date_max="2026-03-31")["total"] == 1
    assert search(tiers="baraka")["total"] == 1
    assert search(numero="FAC-2026")["total"] == 1
    assert search(q="introuvable")["total"] == 0
    assert search(q="100%_")["total"] == 0  # caracteres LIKE echappes


def test_bus_invoice_is_linked_to_scanned_invoice(client, tenant, invoice_pdf):
    scanned = tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]
    bus = client.post("/exchange/notify", headers=tenant.headers, json={
        "object_type": "facture", "external_id": "FAC-2026-0145", "version": 1,
        "payload": {"numero_facture": "FAC-2026-0145", "montant_total_ttc": 202300, "statut_paiement": "payee"},
    }).json()["data"]
    assert tenant.get(bus["document_id"])["document_lie"] == scanned["id"]
    assert tenant.get(scanned["id"])["document_lie"] == bus["document_id"]


def test_stats_and_document_analytics(client, tenant, invoice_pdf, contract_scan):
    tenant.upload("f.pdf", invoice_pdf)
    tenant.upload("c.pdf", contract_scan)
    client.post("/exchange/notify", headers=tenant.headers, json={
        "object_type": "facture", "external_id": "FAC-BUS-1", "version": 1,
        "payload": {"numero_facture": "FAC-BUS-1", "montant_total_ttc": 1000, "date_facture": "2026-03-01"}})
    stats = client.get("/api/v1/stats", headers=tenant.headers).json()["data"]
    assert stats["total"] == 3 and stats["recus_du_bus"] == 1
    assert "montant_factures" not in stats and "factures_impayees" not in stats

    data = client.get("/api/v1/analytics", headers=tenant.headers).json()["data"]
    assert set(data) == {"par_categorie", "par_statut", "origine", "mensuel"}
    per_category = {r["categorie"]: r["nombre"] for r in data["par_categorie"]}
    assert per_category == {"facture": 2, "contrat": 1}
    assert data["origine"]["importes"] == 2 and data["origine"]["agent_facturation"] == 1
    assert sum(data["par_statut"].values()) == 3
    monthly = data["mensuel"]
    assert len(monthly["labels"]) == 12 and monthly["documents"][-1] == 3
    assert monthly["importes"][-1] == 2 and monthly["agent_facturation"][-1] == 1


def test_scan_with_arabic_text(tenant):
    pdf = make_scanned_pdf("FACTURE N F-55\nTotal TTC : 11 900,00 DA")
    doc = tenant.get(tenant.upload("ar.pdf", pdf).json()["data"]["acceptes"][0]["id"])
    assert doc["categorie"] == "facture"
    assert "ara" in doc["ocr"]["langues"] or "fra" in doc["ocr"]["langues"]


class _BrokenStorage:
    """Stockage indisponible (Nextcloud arrete) : toute operation echoue."""
    name = "nextcloud"

    def __getattr__(self, item):
        from app.services.storage import StorageError

        def fail(*args, **kwargs):
            raise StorageError("Nextcloud injoignable : ConnectError")
        return fail


def test_storage_outage_never_loses_documents(client, make_tenant, invoice_pdf):
    from app.services import storage as storage_module

    tenant = make_tenant({"archivage_automatique": True})
    healthy = storage_module.get_storage()
    storage_module.set_storage(_BrokenStorage())
    try:
        doc = tenant.get(tenant.upload("f.pdf", invoice_pdf).json()["data"]["acceptes"][0]["id"])
        assert doc["statut"] == "a_valider" and "differe" in doc["erreur"]
        bus = client.post("/exchange/notify", headers=tenant.headers, json={
            "object_type": "facture", "external_id": "FAC-PANNE", "version": 1,
            "payload": {"numero_facture": "FAC-PANNE", "montant_total_ttc": 10}}).json()
        assert bus["status"] == "ok" and bus["data"]["action"] == "en_attente_archivage"
    finally:
        storage_module.set_storage(healthy)

    # Retour du stockage : l'archivage manuel aboutit pour les deux documents.
    for doc_id in (doc["id"], bus["data"]["document_id"]):
        r = client.post(f"/api/v1/documents/{doc_id}/archive", headers=tenant.headers).json()
        assert r["data"]["statut"] == "archive" and r["data"]["erreur"] is None
        assert client.get(f"/api/v1/documents/{doc_id}/integrity", headers=tenant.headers).json()["data"]["integre"]
