"""
Enveloppe de reponse standard du contrat d'integration (section 4) :

    { "status": "ok" | "error", "data": {...} | null, "error": "message" | null }

Toutes les routes JSON de l'agent passent par `ok()` / `fail()`, et les
gestionnaires d'exceptions ci-dessous garantissent que meme une erreur
inattendue (validation, 404, exception Python) respecte cette structure.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("docvault")


def ok(data: Any = None) -> dict:
    return {"status": "ok", "data": jsonable_encoder(data), "error": None}


def fail(message: str, status_code: int = 400, data: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": "error", "data": jsonable_encoder(data), "error": message},
    )


class AgentError(Exception):
    """Erreur metier convertie en enveloppe {status: error}."""

    def __init__(self, message: str, status_code: int = 400, data: Any = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.data = data


def _is_ui(request: Request) -> bool:
    return request.url.path.startswith("/ui")


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AgentError)
    async def _agent_error(request: Request, exc: AgentError):
        if _is_ui(request) and exc.status_code == 401:
            return RedirectResponse("/ui/connexion", status_code=303)
        return fail(exc.message, exc.status_code, exc.data)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if _is_ui(request) and exc.status_code == 401:
            return RedirectResponse("/ui/connexion", status_code=303)
        message = exc.detail if isinstance(exc.detail, str) else "Erreur HTTP"
        return fail(message, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        details = [
            {"champ": ".".join(str(p) for p in e.get("loc", [])), "message": e.get("msg")}
            for e in exc.errors()
        ]
        return fail("Requete invalide", 422, {"details": details})

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        # Aucune donnee metier n'est journalisee : uniquement le type d'erreur et la route.
        log.exception("Erreur inattendue sur %s %s", request.method, request.url.path)
        return fail("Erreur interne de l'agent", 500)
