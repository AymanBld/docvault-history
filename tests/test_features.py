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







# ------------------------------------------------------------------- Securite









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






# ---------------------------------------------------------------------- Roles





# ---------------------------------------------------------------- Cycle de vie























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









# ------------------------------------------------- Taches de fond, import auto









# ------------------------------------------------------------ Interface v2
