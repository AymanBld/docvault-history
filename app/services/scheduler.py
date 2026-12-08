"""
Taches periodiques (thread de fond, toutes les SCHEDULER_INTERVAL secondes).

Pour chaque entreprise active :
  * import : dossier surveille et boite IMAP ;
  * alertes de fin de contrat et de fin de conservation ;
  * resume quotidien par e-mail (une fois par jour).
Chaque alerte n'est envoyee qu'une fois par document et par type (Document.alerts_sent).
"""
from __future__ import annotations

import logging
import threading
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..database import SessionLocal
from ..models import Tenant, TenantState, utcnow
from . import inbox, lifecycle, notifications
from .pipeline import contracts_expiring, send_alert, tenant_config

log = logging.getLogger("docvault.scheduler")
_stop = threading.Event()
_thread: threading.Thread | None = None


def _alert_once(db: Session, tenant: Tenant, doc, event_type: str, severity: str, data: dict) -> bool:
    if event_type in (doc.alerts_sent or []):
        return False
    send_alert(db, tenant, doc, event_type, severity, {"document_id": doc.id, "reference": doc.reference, **data})
    return True


def run_tenant(db: Session, tenant: Tenant) -> dict:
    config = tenant_config(tenant)
    report = {"import_dossier": inbox.poll_watched_folder(db, tenant), "import_email": inbox.poll_imap(db, tenant)}
    alerts = 0
    if config["alertes_actives"]:
        for doc in contracts_expiring(db, tenant.id, config["delai_alerte_contrat_jours"]):
            kind = "contrat_expire" if doc.expiry_date < date.today() else "contrat_expire_bientot"
            alerts += _alert_once(db, tenant, doc, kind, "medium", {"date_fin": doc.expiry_date.isoformat()})
        for doc in lifecycle.expired_documents(db, tenant.id):
            alerts += _alert_once(db, tenant, doc, "conservation_echue", "info",
                                  {"conserver_jusqu_au": doc.retention_until.isoformat()})
        db.commit()
    report["alertes"] = alerts
    last = tenant.last_scheduler_run
    if last is None or last.date() < date.today():
        report["resume_email"] = notifications.send_digest(db, tenant)
    tenant.last_scheduler_run = utcnow()
    db.commit()
    return report


def run_once() -> None:
    with SessionLocal() as db:
        tenants = db.execute(select(Tenant).where(Tenant.state == TenantState.RUNNING.value)).scalars().all()
        for tenant in tenants:
            try:
                run_tenant(db, tenant)
            except Exception:
                db.rollback()
                log.exception("Tache periodique en echec pour un tenant")


def _loop() -> None:
    delay = 15  # premier passage peu apres le demarrage, puis a intervalle regulier
    while not _stop.wait(delay):
        run_once()
        delay = get_settings().scheduler_interval


def start() -> None:
    global _thread
    if not get_settings().scheduler_enabled or (_thread and _thread.is_alive()):
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="docvault-scheduler", daemon=True)
    _thread.start()


def stop() -> None:
    _stop.set()
