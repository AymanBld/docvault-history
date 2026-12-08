"""
Import automatique des documents.

1. Boite e-mail (IMAP, facultatif, par entreprise) : les pieces jointes PDF
   et images des messages non lus sont importees puis le message est marque
   lu. Le mot de passe est stocke chiffre. Le serveur IMAP est un service
   declare par l'entreprise elle-meme (contrat, section 7).
2. Dossier surveille : tout fichier depose dans
   `DocVault/<entreprise>/_A_traiter/` (par exemple depuis l'application
   mobile Nextcloud) est importe puis retire du dossier.
"""
from __future__ import annotations

import email
import imaplib
import logging
from email.message import Message

from sqlalchemy.orm import Session

from ..crypto import decrypt
from ..envelope import AgentError
from ..models import DocSource, Tenant
from . import jobs
from .pipeline import ALLOWED_TYPES, ingest_upload, tenant_config
from .storage import StorageError, get_storage, tenant_prefix

log = logging.getLogger("docvault.inbox")
WATCHED_FOLDER = "_A_traiter"


def attachments(message: Message) -> list[tuple[str, bytes, str]]:
    found = []
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        filename = part.get_filename()
        ctype = part.get_content_type()
        if not filename and ctype not in ALLOWED_TYPES:
            continue
        payload = part.get_payload(decode=True)
        if payload and (ctype in ALLOWED_TYPES or (filename or "").lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"))):
            found.append((filename or f"piece_jointe.{ctype.split('/')[-1]}", payload, ctype))
    return found


def _ingest(db: Session, tenant: Tenant, name: str, content: bytes, ctype: str | None, source: str, action: str) -> bool:
    try:
        doc = ingest_upload(db, tenant, name, content, ctype, "systeme", source=source, tags=[source])
    except AgentError as exc:
        db.rollback()
        log.info("Fichier importe ignore (%s)", exc.message[:80])
        return False
    jobs.submit(tenant.id, doc.id)
    return True


def poll_imap(db: Session, tenant: Tenant, client_factory=None) -> int:
    config = tenant_config(tenant)
    if not config["imap_actif"] or not config["imap_hote"] or not config["imap_utilisateur"]:
        return 0
    password = decrypt((tenant.secrets_enc or {}).get("imap_mot_de_passe"))
    if not password:
        return 0
    factory = client_factory or (lambda host, port: imaplib.IMAP4_SSL(host, port, timeout=30))
    imported = 0
    try:
        client = factory(config["imap_hote"], config["imap_port"])
        client.login(config["imap_utilisateur"], password)
        client.select(config["imap_dossier"] or "INBOX")
        status, data = client.search(None, "UNSEEN")
        for num in (data[0].split() if status == "OK" and data and data[0] else [])[:50]:
            status, msg_data = client.fetch(num, "(RFC822)")
            if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            message = email.message_from_bytes(msg_data[0][1])
            for name, content, ctype in attachments(message):
                imported += _ingest(db, tenant, name, content, ctype, DocSource.EMAIL.value, "import_email")
            client.store(num, "+FLAGS", "\\Seen")
        client.logout()
    except (imaplib.IMAP4.error, OSError) as exc:
        log.warning("Releve IMAP impossible (%s)", exc.__class__.__name__)
    return imported


def poll_watched_folder(db: Session, tenant: Tenant) -> int:
    if not tenant_config(tenant)["dossier_surveille"]:
        return 0
    storage = get_storage()
    folder = f"{tenant_prefix(tenant.id)}/{WATCHED_FOLDER}"
    imported = 0
    try:
        for name in storage.list_files(folder)[:50]:
            path = f"{folder}/{name}"
            content = storage.get(path)
            if _ingest(db, tenant, name, content, None, DocSource.DOSSIER.value, "import_dossier"):
                imported += 1
            storage.delete(path)
    except StorageError as exc:
        log.warning("Dossier surveille illisible (%s)", exc)
    return imported
