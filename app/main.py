"""Serve the DocVault health contract."""
from fastapi import FastAPI

from .envelope import install_exception_handlers, ok

app = FastAPI(title="DocVault")
install_exception_handlers(app)


@app.get("/health")
def health():
    return ok({"service": "docvault"})
