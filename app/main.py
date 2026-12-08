"""
Agent metier DocVault - gestion documentaire (GED) pour la plateforme multi-agents.

Lancement local :
    uvicorn app.main:app --port 8090

Documentation interactive de l'API : http://localhost:8090/docs
Interface web                       : http://localhost:8090/ui
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import get_settings
from .database import init_db
from .envelope import install_exception_handlers
from .routers import admin, business, contract, documents, public, ui
from .services import jobs, scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")

STATIC_DIR = Path(__file__).resolve().parent / "static"

CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; connect-src 'self'; "
    "frame-src 'self' blob:; object-src 'none'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'; "
    "manifest-src 'self'; worker-src 'self'"
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    jobs.recover()  # documents restes "en traitement" apres un arret : remis en file
    scheduler.start()
    yield
    scheduler.stop()
    jobs.shutdown()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="DocVault - Agent de gestion documentaire",
        description=(
            "Agent metier de la filiere automatisation metier : numerisation OCR (Tesseract) des PDF et images, "
            "classification (factures, contrats, documents administratifs...), extraction des mentions "
            "algeriennes (NIF, NIS, RC, TVA, lignes de facture...), archivage integre dans Nextcloud, recherche "
            "multicritere et en langage naturel, circuit d'approbation, analyses des documents."
        ),
        version=settings.agent_version,
        lifespan=lifespan,
    )
    app.add_middleware(
        SessionMiddleware, secret_key=settings.session_secret, session_cookie="docvault_session",
        max_age=8 * 3600, same_site="lax", https_only=settings.session_https_only,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith(("/ui", "/static", "/partage", "/admin")) or path in ("/", "/sw.js"):
            response.headers.setdefault("Content-Security-Policy", CSP)
            response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
            response.headers.setdefault("Referrer-Policy", "no-referrer" if path.startswith("/partage") else "same-origin")
            response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    install_exception_handlers(app)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    for module in (contract, documents, business, admin, public, ui):
        app.include_router(module.router)

    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/ui", status_code=307)

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # Le service worker doit etre servi a la racine pour couvrir /ui (application installable).
        return FileResponse(STATIC_DIR / "js" / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")

    return app


app = create_app()
