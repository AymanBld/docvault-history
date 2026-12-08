"""Configuration commune des tests : environnement isole (SQLite + stockage temporaires)."""
from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

# L'environnement doit etre fixe AVANT l'import de l'application.
_TMP = Path(tempfile.mkdtemp(prefix="docvault-tests-"))
os.environ.update({
    "DATA_DIR": str(_TMP),
    "PROCESS_INLINE": "true",
    "PARSER_ISOLATION": "false",
    "SCHEDULER_ENABLED": "false",
    "USE_OCRMYPDF": "false",
    "DOCVAULT_ADMIN_TOKEN": "jeton-admin-test",
    "DATABASE_URL": f"sqlite:///{_TMP / 'test.db'}",
    "STAGING_DIR": str(_TMP / "staging"),
    "LOCAL_STORAGE_DIR": str(_TMP / "archive"),
    "NEXTCLOUD_URL": "",
    "NEXTCLOUD_PASSWORD_FILE": "",
    "PUBLIC_URL": "",
    "CLAMAV_HOST": "",
    "SEND_EVENTS": "false",
    "SESSION_SECRET": "secret-de-test",
    "OCR_DPI": "200",
})

import pymupdf as fitz  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

INVOICE_TEXT = """SARL EL BARAKA DISTRIBUTION
Capital social : 1 000 000,00 DA
Cite 200 logements, Bab Ezzouar, Alger - Tel : 023 45 67 89
RC N : 16/00-0123456 B 19   NIF : 001916012345678   NIS : 001916010012345   AI : 16012345678
FACTURE N : FAC-2026-0145
Alger, le 12/03/2026
Client : EURL NOUR INFORMATIQUE
NIF : 000216098765432  RC : 16/00-0987654 B 21
Designation            Qte   Prix unitaire HT   Montant HT
Ordinateur portable     2    85 000,00          170 000,00
Total HT : 170 000,00 DA
TVA 19% : 32 300,00 DA
Total TTC : 202 300,00 DA
Arretee la presente facture a la somme de : deux cent deux mille trois cents dinars algeriens
Mode de paiement : Virement bancaire
Cachet et signature"""

CONTRACT_TEXT = """CONTRAT DE TRAVAIL A DUREE DETERMINEE
Conformement a la loi n 90-11 du 21 avril 1990 relative aux relations de travail
Entre les soussignes :
SARL TECHNO SERVICES, representee par son gerant, ci-apres denommee l'employeur, d'une part,
Et
Monsieur BENALI Karim, ci-apres denomme le salarie, d'autre part,
Il a ete convenu ce qui suit :
Article 1 : Objet
Le present contrat a pour objet le recrutement du salarie en qualite de technicien.
Article 2 : Duree
Le present contrat est conclu pour une duree de 12 mois a compter du 01/02/2026.
Article 3 : Le salaire mensuel de base est fixe a 65 000,00 DA
Fait a Alger, le 25/01/2026, en deux exemplaires.
Lu et approuve"""


INVOICE_EN_TEXT = """INVOICE No. INV-2026-0087
Atlas Trading LLC
12 Harbour Road, Oran
Bill to: Sahara Logistics SPA
Invoice date: 03/04/2026
Description              Qty    Unit price      Amount
Office chairs              4     12 000,00   48 000,00
Desk lamps                 6      2 500,00   15 000,00
Subtotal                                     63 000,00
VAT 19 %                                     11 970,00
Total amount due                             74 970,00
Payment terms: bank transfer within 30 days"""

CONTRACT_EN_TEXT = """SERVICE AGREEMENT
This Service Agreement is entered into by and between:
Atlas Trading LLC, hereinafter referred to as the Client,
and Sahara Logistics SPA, hereinafter referred to as the Provider.
The parties agree as follows:
1. Scope of services: the Provider shall deliver goods to the Client.
2. Term: this agreement shall commence on 01/03/2026 for a period of twelve months.
3. Fees: the Client shall pay 120 000,00 DA per month.
4. Termination: either party may terminate this agreement with 30 days notice.
5. Governing law: this agreement is governed by Algerian law.
Signed in two original copies."""


def make_text_pdf(text: str, fontsize: float = 10) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_textbox(fitz.Rect(40, 40, 555, 800), text, fontsize=fontsize, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def make_scanned_pdf(text: str, dpi: int = 200) -> bytes:
    """PDF 'scanne' : une image de la page, sans aucune couche texte."""
    source = fitz.open(stream=make_text_pdf(text, fontsize=12), filetype="pdf")
    pix = source[0].get_pixmap(dpi=dpi)
    out = fitz.open()
    page = out.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=pix.tobytes("png"))
    data = out.tobytes()
    out.close()
    source.close()
    return data


def _page_image(text: str, dpi: int = 200):
    from PIL import Image

    source = fitz.open(stream=make_text_pdf(text, fontsize=12), filetype="pdf")
    pix = source[0].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    source.close()
    return img


def _image_pdf(img, dpi: float) -> bytes:
    import io

    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PDF", resolution=dpi)
    return buf.getvalue()


def make_degraded_scan(text: str, kind: str) -> tuple[bytes, str]:
    """Scans "de la vraie vie" : (contenu, type MIME).

    pale  : scan delave, flou et bruite ;
    photo : photo de telephone (inclinaison, ombre, basse resolution, JPEG) envoyee en JPEG ;
    rot90 : page numerisee couchee ;
    junk_layer : scan pleine page portant une couche texte parasite ("Scanned with ...").
    """
    import io

    import numpy as np
    from PIL import Image, ImageFilter

    img = _page_image(text)
    rng = np.random.default_rng(7)
    if kind == "pale":
        arr = np.asarray(img, dtype=np.float64) * 0.35 + 150
        blurred = Image.fromarray(arr.astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))
        noisy = np.asarray(blurred, dtype=np.float64) + rng.normal(0, 12, (img.height, img.width))
        return _image_pdf(Image.fromarray(np.clip(noisy, 0, 255).astype(np.uint8)), 200), "application/pdf"
    if kind == "photo":
        photo = img.rotate(3, expand=True, fillcolor=235, resample=Image.BICUBIC)
        arr = np.asarray(photo, dtype=np.float64)
        h, w = arr.shape
        yy, xx = np.mgrid[0:h, 0:w]
        arr = arr * (1 - 0.5 * np.clip(xx / w * 0.7 + yy / h * 0.6 - 0.3, 0, 1))
        photo = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
        photo = photo.resize((1100, int(1100 * photo.height / photo.width)), Image.LANCZOS)
        buf = io.BytesIO()
        photo.convert("RGB").save(buf, "JPEG", quality=55)
        return buf.getvalue(), "image/jpeg"
    if kind == "rot90":
        return _image_pdf(img.rotate(90, expand=True), 200), "application/pdf"
    if kind == "junk_layer":
        pdf = fitz.open(stream=_image_pdf(img, 200), filetype="pdf")
        pdf[0].insert_text((30, 830), "Scanned with MobileScan - www.mobilescan.example - page 1/1", fontsize=7)
        data = pdf.tobytes()
        pdf.close()
        return data, "application/pdf"
    raise ValueError(kind)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


class Tenant:
    def __init__(self, client: TestClient, config: dict | None = None):
        self.id = str(uuid.uuid4())
        self.key = f"tak_{uuid.uuid4().hex}"
        self.client = client
        r = client.post("/tenant/activate", headers=self.headers, json={"config": config or {}})
        assert r.status_code == 200 and r.json()["data"]["activated"] is True, r.text

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}", "X-Tenant-Id": self.id}

    def upload(self, name: str, content: bytes, mime: str = "application/pdf"):
        return self.client.post("/api/v1/documents", headers=self.headers, files=[("files", (name, content, mime))])

    def get(self, doc_id: str) -> dict:
        r = self.client.get(f"/api/v1/documents/{doc_id}", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()["data"]


@pytest.fixture
def tenant(client):
    return Tenant(client)


@pytest.fixture
def make_tenant(client):
    return lambda config=None: Tenant(client, config)


@pytest.fixture
def ui_login(monkeypatch):
    """Connexion a l'interface via le noyau (simule) : login(browser, tenant, role="company_admin")."""
    from app.routers import ui

    accounts: dict[tuple[str, str], dict] = {}
    monkeypatch.setattr(ui, "login_with_noyau", lambda email, password: accounts.get((email, password)))

    def login(browser: TestClient, tenant: "Tenant | None", role: str = "company_admin", password: str = "mot-de-passe"):
        email = f"{role}.{tenant.id[:8]}@exemple.dz" if tenant else "inconnu@exemple.dz"
        if tenant:
            accounts[(email, "mot-de-passe")] = {"company_id": tenant.id, "role": role}
        return browser.post("/ui/connexion", data={"mode": "noyau", "email": email, "password": password},
                            follow_redirects=False)
    return login


@pytest.fixture
def invoice_pdf() -> bytes:
    return make_text_pdf(INVOICE_TEXT)


@pytest.fixture
def contract_scan() -> bytes:
    return make_scanned_pdf(CONTRACT_TEXT)
