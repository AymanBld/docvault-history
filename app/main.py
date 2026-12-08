"""Serve the DocVault health contract."""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .database import init_db

from .envelope import install_exception_handlers, ok

@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="DocVault", lifespan=lifespan)
install_exception_handlers(app)


@app.get("/health")
def health():
    return ok({"service": "docvault"})
