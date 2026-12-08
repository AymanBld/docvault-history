"""Serve DocVault with a persistent tenant and session boundary."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import get_settings
from .database import init_db
from .envelope import install_exception_handlers
from .routers import contract, documents, ui


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


settings = get_settings()
app = FastAPI(title="DocVault", version=settings.agent_version, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware, secret_key=settings.session_secret, session_cookie="docvault_session",
    max_age=8 * 3600, same_site="lax", https_only=settings.session_https_only,
)
install_exception_handlers(app)
app.include_router(contract.router)
app.include_router(documents.router)
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")
app.include_router(ui.router)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/ui", status_code=307)
