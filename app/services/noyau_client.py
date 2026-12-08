"""Authenticate a company account through the Noyau."""
from __future__ import annotations

import logging

import httpx

from ..config import get_settings

log = logging.getLogger("docvault.noyau")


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
