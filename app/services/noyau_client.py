"""
Appels sortants vers le noyau - les SEULS appels reseau de l'agent avec Nextcloud.

  * POST {NOYAU_URL}/webhooks/agent-events : alertes (contrat 5) ;
  * POST {NOYAU_URL}/auth/login            : connexion a l'interface avec un
    compte du noyau (permet de recuperer le company_id de l'utilisateur).

L'agent n'appelle jamais un autre agent directement (contrat 1 et 6).
Les alertes ne contiennent que des references (jamais le texte OCR, ni de
montant ou de donnee personnelle) ; elles sont envoyees dans un thread
pour ne jamais ralentir la reponse faite au noyau.
"""
from __future__ import annotations

import logging
import threading

import httpx

from ..config import get_settings

log = logging.getLogger("docvault.noyau")

SEVERITIES = {"info", "low", "medium", "high", "critical"}


def _post_event(tenant_id: str, api_key: str, event_type: str, severity: str, data: dict) -> bool:
    settings = get_settings()
    try:
        response = httpx.post(
            f"{settings.noyau_url}/webhooks/agent-events",
            headers={"Authorization": f"Bearer {api_key}", "X-Tenant-Id": tenant_id},
            json={"event_type": event_type, "severity": severity, "data": data},
            timeout=settings.noyau_timeout,
        )
        if response.status_code >= 400:
            log.warning("Webhook %s refuse par le noyau (HTTP %s)", event_type, response.status_code)
            return False
        return True
    except httpx.HTTPError as exc:
        log.warning("Noyau injoignable pour l'evenement %s (%s)", event_type, exc.__class__.__name__)
        return False


def send_event(tenant_id: str, api_key: str, event_type: str, severity: str = "info",
               data: dict | None = None, wait: bool = False) -> None:
    if not get_settings().send_events:
        return
    severity = severity if severity in SEVERITIES else "info"
    args = (tenant_id, api_key, event_type, severity, {"agent": "docvault", **(data or {})})
    if wait:
        _post_event(*args)
    else:
        threading.Thread(target=_post_event, args=args, daemon=True).start()


def login_with_noyau(email: str, password: str) -> dict | None:
    """Retourne {"company_id", "role"} si le noyau accepte les identifiants, sinon None."""
    settings = get_settings()
    try:
        response = httpx.post(
            f"{settings.noyau_url}/auth/login",
            data={"username": email, "password": password},
            timeout=settings.noyau_timeout,
        )
    except httpx.HTTPError:
        raise ConnectionError("Le noyau est injoignable")
    if response.status_code != 200:
        return None
    body = response.json()
    if not body.get("company_id"):
        return None
    return {"company_id": body["company_id"], "role": body.get("role")}
