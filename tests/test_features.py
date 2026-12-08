"""Fonctionnalites v2 : metadonnees enrichies, securite, roles, cycle de vie, export, import automatique..."""
from __future__ import annotations

import email.message
import socket
import struct
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database import SessionLocal
from app.main import app
from app.models import Document, Tenant
from scripts.generate_samples import SAMPLES
from tests.conftest import CONTRACT_TEXT, INVOICE_TEXT, make_text_pdf

HIDDEN = {"presence_prix_unitaire", "presence_designation", "presence_cachet", "mention_signature", "date_fin_calculee",
          "tacite_reconduction", "lignes"}


def upload(t, name, content, mime="application/pdf"):
    r = t.upload(name, content, mime)
    assert r.status_code == 200, r.text
    return t.get(r.json()["data"]["acceptes"][0]["id"])


# ---------------------------------------------------------------- Metadonnees

@pytest.mark.parametrize("name", list(SAMPLES))
def test_every_sample_has_at_least_five_metadata(make_tenant, name):
    t = make_tenant()
    doc = upload(t, name, SAMPLES[name]())
    business = {k: v for k, v in doc["metadonnees"].items() if k not in HIDDEN and v not in (None, "", [])}
    assert len(business) >= 5, (name, business)
    assert doc["categorie"] != "autre"


def test_invoice_line_items_with_exact_prices(tenant):
    doc = upload(tenant, "facture.pdf", SAMPLES["facture_el_baraka_native.pdf"]())
    m = doc["metadonnees"]
    assert m["lignes"] == [
        {"designation": 'Ordinateur portable 15"', "quantite": 2.0, "prix_unitaire": 85000.0, "montant": 170000.0},
        {"designation": "Imprimante laser", "quantite": 1.0, "prix_unitaire": 30000.0, "montant": 30000.0},
    ]
    assert m["total_lignes_ht"] == m["montant_ht"] == 200000.0
    assert m["wilaya"] == "Alger" and m["devise"] == "DZD" and m["periode"] == "2026-03"
    assert m["adresse_emetteur"].startswith("Cite 200 logements")
    codes = {c["code"]: c["ok"] for c in doc["controles"]["items"]}
    assert codes["lignes_coherentes"] is True


def test_scanned_invoice_reads_table_rows(make_tenant):
    tenant = make_tenant({"archivage_automatique": True})
    doc = upload(tenant, "bouzid.pdf", SAMPLES["facture_bouzid_especes_scan.pdf"]())
    m = doc["metadonnees"]
    assert doc["ocr"]["methode"] == "ocr"
    assert m["montant_ttc"] == 45071.25 and m["droit_timbre"] == 446.25
    assert {line["designation"] for line in m["lignes"]} == {"Ramette papier A4", "Classeurs"}
    assert doc["statut"] == "archive"


# ------------------------------------------------------------------- Securite

def test_api_keys_are_never_stored_in_clear(tenant):
    with SessionLocal() as db:
        row = db.get(Tenant, tenant.id)
        assert row.api_key is None
        assert row.api_key_hash and len(row.api_key_hash) == 64
        assert tenant.key not in (row.api_key_enc or "")


def test_v1_plaintext_keys_are_migrated(client):
    from app.crypto import hash_secret
    from app.database import _migrate_plaintext_keys

    with SessionLocal() as db:
        db.add(Tenant(id="legacy-v1", api_key="tak_ancienne_cle", config={}, secrets_enc={}))
        db.commit()
    _migrate_plaintext_keys()
    with SessionLocal() as db:
        row = db.get(Tenant, "legacy-v1")
        assert row.api_key is None and row.api_key_hash == hash_secret("tak_ancienne_cle")
    r = client.get("/api/v1/stats", headers={"Authorization": "Bearer tak_ancienne_cle", "X-Tenant-Id": "legacy-v1"})
    assert r.status_code == 200


def test_login_rate_limit(client, ui_login):
    from app import ratelimit

    ratelimit.reset_all()
    with TestClient(app) as browser:
        codes = [ui_login(browser, None, password="faux").status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    ratelimit.reset_all()




class FakeClamd(threading.Thread):
    def __init__(self, reply: bytes):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.reply = reply

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                data = conn.recv(10)
                if data.startswith(b"zPING"):
                    conn.sendall(b"PONG\0")
                    continue
                while True:
                    size = struct.unpack(">I", conn.recv(4, socket.MSG_WAITALL))[0]
                    if size == 0:
                        break
                    conn.recv(size, socket.MSG_WAITALL)
                conn.sendall(self.reply)


@pytest.mark.parametrize("reply,expected", [(b"stream: Eicar-Test-Signature FOUND\0", 400), (b"stream: OK\0", 200)])
def test_antivirus_scan(tenant, reply, expected):
    server = FakeClamd(reply)
    server.start()
    settings = get_settings()
    object.__setattr__(settings, "clamav_host", "127.0.0.1")
    object.__setattr__(settings, "clamav_port", server.port)
    try:
        r = tenant.upload("virus.pdf", make_text_pdf(f"Document {reply[:8]!r}\nFACTURE N F-{expected}"))
        assert r.status_code == expected, r.text
        if expected == 400:
            assert "antivirus" in r.json()["error"]
    finally:
        object.__setattr__(settings, "clamav_host", "")
        server.sock.close()


def test_isolated_parser_process():
    from app.services.isolation import extract_text_safely

    settings = get_settings()
    object.__setattr__(settings, "parser_isolation", True)
    try:
        result = extract_text_safely(make_text_pdf(INVOICE_TEXT), "fra")
        assert "FAC-2026-0145" in result.text
        from app.services.ocr import OCRError
        with pytest.raises(OCRError):
            extract_text_safely(b"%PDF-1.4 casse", "fra")
    finally:
        object.__setattr__(settings, "parser_isolation", False)


# ---------------------------------------------------------------------- Roles

def test_company_user_role_is_restricted(tenant, invoice_pdf, monkeypatch):
    from app.routers import ui

    doc = upload(tenant, "f.pdf", invoice_pdf)
    monkeypatch.setattr(ui, "login_with_noyau", lambda e, p: {"company_id": tenant.id, "role": "company_user"})
    with TestClient(app) as browser:
        r = browser.post("/ui/connexion", data={"mode": "noyau", "email": "u@x.dz", "password": "p"}, follow_redirects=False)
        assert r.headers["location"] == "/ui"
        h = {"X-Requested-With": "DocVault"}
        assert browser.get("/api/v1/me").json()["data"]["role"] == "utilisateur"
        assert browser.put("/api/v1/settings", json={"seuil_confiance": 0.5}, headers=h).status_code == 403
        assert browser.post(f"/api/v1/documents/{doc['id']}/workflow", json={"action": "approuver"}, headers=h).status_code == 403
        assert browser.post(f"/api/v1/documents/{doc['id']}/comments", json={"texte": "Vu"}, headers=h).status_code == 200


def test_platform_admin_console(tenant, monkeypatch):
    from app.routers import ui

    with TestClient(app) as browser:
        r = browser.post("/ui/connexion", data={"mode": "admin", "admin_token": "jeton-admin-test"}, follow_redirects=False)
        assert r.headers["location"] == "/ui/admin"
        page = browser.get("/ui/admin")
        assert page.status_code == 200 and tenant.id in page.text
        assert browser.get("/ui", follow_redirects=False).status_code == 303  # pas d'acces a l'espace entreprise
    overview = TestClient(app).get("/api/v1/admin/overview", headers={"X-Admin-Token": "jeton-admin-test"}).json()["data"]
    assert overview["totaux"]["entreprises"] >= 1 and "composants" in overview
    assert TestClient(app).get("/api/v1/admin/overview", headers={"X-Admin-Token": "faux"}).status_code == 403
    assert TestClient(app).get("/api/v1/admin/overview", headers=tenant.headers).status_code == 401
    monkeypatch.setattr(ui, "login_with_noyau", lambda e, p: {"company_id": None, "role": "platform_admin"})
    with TestClient(app) as browser:
        r = browser.post("/ui/connexion", data={"mode": "noyau", "email": "a@x.dz", "password": "p"}, follow_redirects=False)
        assert r.headers["location"] == "/ui/admin"


# ---------------------------------------------------------------- Cycle de vie

def test_approval_workflow(client, make_tenant):
    t = make_tenant({"workflow_approbation": True})
    doc = upload(t, "f.pdf", make_text_pdf(INVOICE_TEXT))
    assert doc["circuit"] == "a_approuver" and doc["sens"] == "achat"
    assert "paiement" not in doc and "echeance" not in doc
    post = lambda action, **kw: client.post(f"/api/v1/documents/{doc['id']}/workflow", headers=t.headers, json={"action": action, **kw})
    assert post("bon_a_payer").status_code == 409
    assert post("rejeter").status_code == 422  # motif obligatoire
    assert post("approuver").json()["data"]["circuit"] == "approuvee"
    assert post("bon_a_payer").json()["data"]["circuit"] == "bon_a_payer"
    final = post("payer").json()["data"]
    assert final["circuit"] == "payee"



def test_tags_comments_and_tag_search(client, tenant, invoice_pdf):
    doc = upload(tenant, "f.pdf", invoice_pdf)
    client.put(f"/api/v1/documents/{doc['id']}/tags", headers=tenant.headers, json={"etiquettes": ["Chantier-Blida", "2026"]})
    client.post(f"/api/v1/documents/{doc['id']}/comments", headers=tenant.headers, json={"texte": "Verifie par la compta"})
    assert tenant.get(doc["id"])["etiquettes"] == ["2026", "chantier-blida"]
    assert client.get(f"/api/v1/documents/{doc['id']}/comments", headers=tenant.headers).json()["data"][0]["texte"] == "Verifie par la compta"
    assert client.get("/api/v1/documents", headers=tenant.headers, params={"etiquette": "chantier-blida"}).json()["data"]["total"] == 1


def test_share_links(client, tenant, invoice_pdf):
    doc = upload(tenant, "f.pdf", invoice_pdf)
    assert client.post(f"/api/v1/documents/{doc['id']}/archive", headers=tenant.headers).status_code == 200
    link = client.post(f"/api/v1/documents/{doc['id']}/shares", headers=tenant.headers,
                       json={"jours": 400, "mot_de_passe": "secret", "max_telechargements": 2}).json()["data"]
    assert link["url"].startswith("/partage/") and link["mot_de_passe"]
    public = TestClient(app)
    assert public.get(link["url"]).status_code == 200
    assert public.post(link["url"], data={"mot_de_passe": "faux"}).status_code == 403
    r = public.post(link["url"], data={"mot_de_passe": "secret"})
    assert r.status_code == 200 and r.content == invoice_pdf
    public.post(link["url"], data={"mot_de_passe": "secret"})
    assert public.post(link["url"], data={"mot_de_passe": "secret"}).status_code == 410  # quota atteint
    shares = client.get(f"/api/v1/documents/{doc['id']}/shares", headers=tenant.headers).json()["data"]
    assert shares[0]["statut"] == "epuise"
    link2 = client.post(f"/api/v1/documents/{doc['id']}/shares", headers=tenant.headers, json={"jours": 1}).json()["data"]
    client.delete(f"/api/v1/shares/{link2['id']}", headers=tenant.headers)
    assert public.get(link2["url"]).status_code == 404


def test_versions(client, tenant, invoice_pdf):
    v1 = upload(tenant, "f.pdf", invoice_pdf)
    assert client.post(f"/api/v1/documents/{v1['id']}/archive", headers=tenant.headers).status_code == 200
    corrected = make_text_pdf(INVOICE_TEXT.replace("Imprimante", "Ecran"))
    r = client.post(f"/api/v1/documents/{v1['id']}/versions", headers=tenant.headers,
                    files={"file": ("f_corrigee.pdf", corrected, "application/pdf")})
    v2 = tenant.get(r.json()["data"]["id"])
    assert v2["version"] == 2 and v2["document_parent"] == v1["id"]
    assert v2["doublon_probable_de"] is None  # une version n'est pas un doublon
    if v2["statut"] != "archive":
        client.post(f"/api/v1/documents/{v2['id']}/archive", headers=tenant.headers)
    assert tenant.get(v1["id"])["remplace_par"] == v2["id"]
    ids = [d["id"] for d in client.get("/api/v1/documents", headers=tenant.headers).json()["data"]["items"]]
    assert v2["id"] in ids and v1["id"] not in ids
    all_ids = [d["id"] for d in client.get("/api/v1/documents", headers=tenant.headers, params={"versions": "1"}).json()["data"]["items"]]
    assert v1["id"] in all_ids


def test_legal_hold_and_destruction(client, tenant, invoice_pdf):
    from app.services.storage import get_storage

    doc = upload(tenant, "f.pdf", invoice_pdf)
    archive = client.post(f"/api/v1/documents/{doc['id']}/archive", headers=tenant.headers)
    assert archive.status_code == 200
    doc = archive.json()["data"]
    assert doc["archive"]["conserver_jusqu_au"] == "2036-03-12"
    with SessionLocal() as db:
        db.get(Document, doc["id"]).retention_until = date.today() - timedelta(days=1)
        db.commit()
    destroy = lambda c: client.post(f"/api/v1/documents/{doc['id']}/destroy", headers=tenant.headers, json={"confirmation": c})
    client.post(f"/api/v1/documents/{doc['id']}/legal-hold", headers=tenant.headers, json={"actif": True, "motif": "litige"})
    assert destroy(doc["reference"]).status_code == 409
    client.post(f"/api/v1/documents/{doc['id']}/legal-hold", headers=tenant.headers, json={"actif": False})
    assert client.get("/api/v1/retention", headers=tenant.headers).json()["data"][0]["id"] == doc["id"]
    assert destroy("mauvaise").status_code == 422
    assert destroy(doc["reference"]).json()["data"]["detruit"] is True
    assert not get_storage().exists(doc["archive"]["chemin"])
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=tenant.headers).status_code == 404
    assert client.get("/api/v1/retention", headers=tenant.headers).json()["data"] == []


def test_probable_duplicate_detection(tenant):
    first = upload(tenant, "a.pdf", make_text_pdf(INVOICE_TEXT))
    second = upload(tenant, "b.pdf", make_text_pdf(INVOICE_TEXT + "\nCopie client"))
    assert second["doublon_probable_de"] == first["id"] and second["statut"] == "a_valider"


def test_scanned_duplicates_detected_without_false_positives(make_tenant):
    from scripts.generate_samples import ATTESTATION, BAIL, CONTRAT_CDD, scanned_pdf, text_pdf

    t = make_tenant()
    distinct = [upload(t, n, SAMPLES[n]()) for n in SAMPLES]
    assert all(d["doublon_probable_de"] is None for d in distinct), [d["fichier"] for d in distinct if d["doublon_probable_de"]]
    rescan = upload(t, "contrat_rescanne.pdf", scanned_pdf(CONTRAT_CDD, seed=9))  # meme contrat, autre scan
    original = next(d for d in distinct if d["fichier"].startswith("contrat_cdd"))
    assert rescan["doublon_probable_de"] == original["id"]


def test_invoices_from_same_supplier_are_not_duplicates(tenant):
    first = upload(tenant, "f1.pdf", make_text_pdf(INVOICE_TEXT))
    other = upload(tenant, "f2.pdf", make_text_pdf(INVOICE_TEXT.replace("FAC-2026-0145", "FAC-2026-0999")))
    assert first["doublon_probable_de"] is None and other["doublon_probable_de"] is None


def test_multi_document_pdf_split(client, tenant):
    import pymupdf as fitz

    pdf = fitz.open()
    for text in (INVOICE_TEXT, CONTRACT_TEXT):
        pdf.insert_pdf(fitz.open(stream=make_text_pdf(text), filetype="pdf"))
    doc = upload(tenant, "lot.pdf", pdf.tobytes())
    assert doc["statut"] == "a_valider" and len(doc["classification"]["scission"]) == 2
    parts = client.post(f"/api/v1/documents/{doc['id']}/split", headers=tenant.headers).json()["data"]["parties"]
    assert sorted(tenant.get(p["id"])["categorie"] for p in parts) == ["contrat", "facture"]
    assert client.get(f"/api/v1/documents/{doc['id']}", headers=tenant.headers).status_code == 404



def test_learning_from_human_validation(client):
    from app.services import learning

    with SessionLocal() as db:
        db.add(Tenant(id="apprenant", api_key_hash="x" * 64, config={}, secrets_enc={}))
        db.commit()
        for _ in range(4):
            learning.learn(db, "apprenant", "contrat", "engagement mission consultant honoraires livrables")
            learning.learn(db, "apprenant", "facture", "commande articles livraison quantite remise")
        db.commit()
        category, probability = learning.predict(db, "apprenant", "mission de consultant honoraires mensuels")
        assert category == "contrat" and probability > 0.8


def test_bus_reference_objects_and_three_way_matching(client, tenant):
    notify = lambda body: client.post("/exchange/notify", headers=tenant.headers, json=body).json()
    notify({"object_type": "commande", "external_id": "CMD-2026-0001", "version": 1,
            "payload": {"numero_commande": "CMD-2026-0001", "montant_total_ht": 170000.0, "statut": "confirmee"}})
    notify({"object_type": "expedition", "external_id": "EXP-1", "version": 1,
            "payload": {"numero_expedition": "EXP-1", "reference_commande": "CMD-2026-0001", "statut": "livree"}})
    doc = upload(tenant, "f.pdf", make_text_pdf(INVOICE_TEXT + "\nBon de commande N : CMD-2026-0001"))
    match = client.get(f"/api/v1/documents/{doc['id']}/matching", headers=tenant.headers).json()["data"]
    assert match["commande"]["numero"] == "CMD-2026-0001" and match["expedition"]["statut"] == "livree"
    assert match["concordant"] is True


# ---------------------------------------------------------- Recherche, exports

def test_natural_language_and_fuzzy_search(client, tenant, invoice_pdf, contract_scan):
    upload(tenant, "f.pdf", invoice_pdf)
    upload(tenant, "c.pdf", contract_scan)
    search = lambda q: client.get("/api/v1/documents", headers=tenant.headers, params={"q": q}).json()["data"]
    r = search("factures de baraka en mars 2026")
    assert r["total"] == 1 and any("mars 2026" in label for label in r["interpretation"])
    assert search("contrats de 2026")["total"] == 1
    assert search("factures de plus de 300 000 DA")["total"] == 0
    fuzzy = search("barka")
    assert fuzzy["total"] == 1 and fuzzy["suggestion"] == "baraka"
    assert "<mark>" in (search("ordinateur")["items"][0]["extrait"] or "")


def test_invoice_direction_and_documents_export(client, make_tenant):
    seller = make_tenant({"raison_sociale": "SARL EL BARAKA DISTRIBUTION", "nif_entreprise": "001916012345678"})
    sale = upload(seller, "vente.pdf", make_text_pdf(INVOICE_TEXT))
    assert sale["sens"] == "vente"
    purchase_text = INVOICE_TEXT.replace("SARL EL BARAKA DISTRIBUTION", "SARL AUTRE FOURNISSEUR").replace(
        "001916012345678", "001916099999999").replace("FAC-2026-0145", "FA-77").replace(
        "Total HT : 170 000,00", "Total HT : 10 000,00").replace("TVA 19% : 32 300,00", "TVA 9% : 900,00").replace(
        "Total TTC : 202 300,00", "Total TTC : 10 900,00").replace("85 000,00          170 000,00", "5 000,00          10 000,00")
    purchase = upload(seller, "achat.pdf", make_text_pdf(purchase_text))
    assert purchase["sens"] == "achat"
    for removed in ("/api/v1/g50", "/api/v1/exports/factures.csv", "/api/v1/exports/factures.xlsx", "/api/v1/payments",
                    "/api/v1/calendar.ics", "/api/v1/suppliers", "/api/v1/audit", "/api/v1/audit/verify"):
        assert client.get(removed, headers=seller.headers).status_code == 404, removed
    docs_csv = client.get("/api/v1/exports/documents.csv", headers=seller.headers)
    assert docs_csv.status_code == 200 and docs_csv.content.startswith(b"\xef\xbb\xbf")
    assert b"Reference;Fichier" in docs_csv.content and b"FA-77" in docs_csv.content
    assert b"Echeance" not in docs_csv.content and b"Paiement" not in docs_csv.content


def test_viewer_pages_and_locate(client, tenant, contract_scan):
    doc = upload(tenant, "c.pdf", contract_scan)
    png = client.get(f"/api/v1/documents/{doc['id']}/pages/1", headers=tenant.headers)
    assert png.status_code == 200 and png.content.startswith(b"\x89PNG")
    assert client.get(f"/api/v1/documents/{doc['id']}/pages/9", headers=tenant.headers).status_code == 404
    zones = client.get(f"/api/v1/documents/{doc['id']}/locate", headers=tenant.headers, params={"champ": "salaire"}).json()["data"]["zones"]
    assert zones and zones[0]["page"] == 1 and 0 < zones[0]["x"] < 1


def test_bulk_actions(client, make_tenant):
    t = make_tenant({"archivage_automatique": False})
    ids = [upload(t, f"{i}.pdf", make_text_pdf(INVOICE_TEXT.replace("FAC-2026-0145", f"FAC-9{i}")))["id"] for i in range(3)]
    r = client.post("/api/v1/documents/bulk", headers=t.headers, json={"ids": ids[:2], "action": "archiver"}).json()["data"]
    assert len(r["traites"]) == 2
    r = client.post("/api/v1/documents/bulk", headers=t.headers, json={"ids": ids, "action": "etiqueter", "etiquettes": ["lot"]}).json()["data"]
    assert len(r["traites"]) == 3
    r = client.post("/api/v1/documents/bulk", headers=t.headers, json={"ids": ids, "action": "supprimer"}).json()["data"]
    assert r["traites"] == [ids[2]] and len(r["erreurs"]) == 2  # les archives ne se suppriment pas


# ------------------------------------------------- Taches de fond, import auto

def test_recovery_of_stuck_documents(tenant, invoice_pdf):
    from app.services import jobs, pipeline

    with SessionLocal() as db:
        doc = pipeline.ingest_upload(db, db.get(Tenant, tenant.id), "bloque.pdf", invoice_pdf, "application/pdf", "api")
        doc_id = doc.id
    assert tenant.get(doc_id)["statut"] == "en_traitement"
    assert jobs.recover() >= 1
    assert tenant.get(doc_id)["statut"] == "a_valider"


def test_watched_folder_and_scheduler_alerts(client, make_tenant, invoice_pdf):
    from app.services import scheduler
    from app.services.storage import get_storage

    t = make_tenant({"dossier_surveille": True})
    get_storage().put(f"{t.id}/_A_traiter/scan_mobile.pdf", invoice_pdf)
    with SessionLocal() as db:
        report = scheduler.run_tenant(db, db.get(Tenant, t.id))
    assert report["import_dossier"] == 1
    assert get_storage().list_files(f"{t.id}/_A_traiter") == []
    docs = client.get("/api/v1/documents", headers=t.headers).json()["data"]["items"]
    assert docs[0]["source"] == "dossier"


def test_imap_import():
    from app.crypto import encrypt
    from app.services import inbox

    message = email.message.EmailMessage()
    message["Subject"] = "Facture"
    message.set_content("Veuillez trouver la facture")
    message.add_attachment(make_text_pdf(INVOICE_TEXT), maintype="application", subtype="pdf", filename="facture_mail.pdf")

    class FakeIMAP:
        seen = []

        def __init__(self, host, port): pass
        def login(self, user, password): assert password == "mdp-imap"
        def select(self, folder): return "OK", [b"1"]
        def search(self, charset, criteria): return "OK", [b"1"]
        def fetch(self, num, parts): return "OK", [(b"1 (RFC822)", message.as_bytes())]
        def store(self, num, flags, value): FakeIMAP.seen.append(num)
        def logout(self): pass

    with SessionLocal() as db:
        tenant = Tenant(id="imap-tenant", api_key_hash="y" * 64, secrets_enc={"imap_mot_de_passe": encrypt("mdp-imap")},
                        config={"imap_actif": True, "imap_hote": "imap.test", "imap_utilisateur": "factures@test.dz"})
        db.add(tenant)
        db.commit()
        assert inbox.poll_imap(db, tenant, client_factory=FakeIMAP) == 1
        assert FakeIMAP.seen == [b"1"]
        doc = db.query(Document).filter_by(tenant_id="imap-tenant").one()
        assert doc.source == "email" and doc.category == "facture"


def test_daily_digest_email(tenant, invoice_pdf, monkeypatch):
    from app.services import notifications

    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self): pass
        def login(self, u, p): pass
        def send_message(self, msg): sent.append(msg)

    monkeypatch.setattr(notifications.smtplib, "SMTP", FakeSMTP)
    settings = get_settings()
    object.__setattr__(settings, "smtp_host", "smtp.test")
    try:
        with SessionLocal() as db:
            row = db.get(Tenant, tenant.id)
            row.config = {**row.config, "emails_notification": "compta@test.dz", "archivage_automatique": False}
            db.commit()
            upload(tenant, "f.pdf", make_text_pdf(INVOICE_TEXT))
            assert notifications.send_digest(db, db.get(Tenant, tenant.id)) is True
    finally:
        object.__setattr__(settings, "smtp_host", "")
    body = sent[0].get_content()
    assert sent[0]["To"] == "compta@test.dz" and "Documents a valider (1)" in body


# ------------------------------------------------------------ Interface v2

def test_all_pages_render_in_three_languages(client, tenant, invoice_pdf, contract_scan, ui_login):
    doc = upload(tenant, "f.pdf", invoice_pdf)
    upload(tenant, "c.pdf", contract_scan)
    with TestClient(app) as browser:
        ui_login(browser, tenant)
        for lang in ("fr", "ar", "en"):
            browser.get(f"/ui/langue/{lang}")
            for path in ["/ui", "/ui/importer", "/ui/documents", "/ui/documents?q=factures+de+baraka", f"/ui/documents/{doc['id']}",
                         "/ui/parametres"]:
                r = browser.get(path)
                assert r.status_code == 200, (lang, path)
            assert ('dir="rtl"' in r.text) == (lang == "ar")
        assert "لوحة القيادة" in browser.get("/ui/langue/ar", follow_redirects=True).text


def test_settings_only_expose_company_profile_and_scanning(client, tenant):
    data = client.get("/api/v1/settings", headers=tenant.headers).json()["data"]
    assert [code for code, _ in data["groupes"]] == ["profil", "traitement"]
    assert {spec["group"] for spec in data["schema"]["properties"].values()} == {"profil", "traitement"}
    assert "imap_hote" not in data["valeurs"] and "delai_alerte_paiement_jours" not in data["valeurs"]
    r = client.put("/api/v1/settings", headers=tenant.headers,
                   json={"raison_sociale": "SARL TEST", "seuil_confiance": 0.8, "imap_hote": "imap.x.dz"})
    assert r.status_code == 200
    with SessionLocal() as db:
        config = db.get(Tenant, tenant.id).config
    assert config["raison_sociale"] == "SARL TEST" and config["seuil_confiance"] == 0.8
    assert config.get("imap_hote", "") == ""


def test_settings_normalize_company_nif(client, tenant):
    path = "/api/v1/settings"
    for entered, expected in (
        (" ٠٠١\u00a0٩١٦-٠١٢‑٣٤٥ ٦٧٨ ", "001916012345678"),
        ("00000 12345 67890 12345", "00000123456789012345"),
        (" ", ""),
    ):
        saved = client.put(path, headers=tenant.headers, json={"nif_entreprise": entered})
        assert saved.status_code == 200
        assert saved.json()["data"]["valeurs"]["nif_entreprise"] == expected
        settings = client.get(path, headers=tenant.headers).json()["data"]["valeurs"]
        assert settings["nif_entreprise"] == expected

    for invalid in ("00191601234567", "NIF 001916012345678", "-"):
        response = client.put(path, headers=tenant.headers, json={"nif_entreprise": invalid, "seuil_confiance": 0.9})
        assert response.status_code == 422
        assert "15 ou 20 chiffres" in response.json()["error"]
        assert client.get(path, headers=tenant.headers).json()["data"]["valeurs"] == settings


def test_health_components(client):
    data = client.get("/health").json()["data"]["composants"]
    assert {"ocr", "stockage", "antivirus", "pdfa", "file_traitement"} <= set(data)


def test_pwa_assets(client):
    assert client.get("/manifest.webmanifest").json()["start_url"] == "/ui"
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/"


def test_tilted_and_shaded_photo_is_deskewed_and_read(tenant):
    """Photo prise de travers (3 degres) avec une ombre : redressement + lecture correcte du salaire."""
    with open("samples/tests/05_photo_contrat_de_travers.jpg", "rb") as f:
        doc = upload(tenant, "photo.jpg", f.read(), "image/jpeg")
    m = doc["metadonnees"]
    assert doc["categorie"] == "contrat" and doc["ocr"]["methode"] == "ocr"
    assert m["salaire"] == 72000.0 and m["partie_2"] == "Monsieur MEZIANE Sara"
    assert abs(doc["classification"]["pages"][0]["redressement"]) > 2
