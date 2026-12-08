"""
Analyse antivirus des fichiers deposes via le demon ClamAV (protocole clamd INSTREAM).

Facultatif : actif si CLAMAV_HOST est defini. Si ClamAV est configure mais
injoignable, le depot est refuse uniquement lorsque CLAMAV_REQUIRED=true.
"""
from __future__ import annotations

import socket
import struct
from dataclasses import dataclass

from ..config import get_settings

CHUNK = 64 * 1024


@dataclass
class ScanResult:
    status: str        # "sain" | "infecte" | "indisponible" | "desactive"
    detail: str = ""


def scan_bytes(content: bytes) -> ScanResult:
    settings = get_settings()
    if not settings.clamav_host:
        return ScanResult("desactive")
    try:
        with socket.create_connection((settings.clamav_host, settings.clamav_port), timeout=30) as sock:
            sock.sendall(b"zINSTREAM\0")
            for start in range(0, len(content), CHUNK):
                chunk = content[start:start + CHUNK]
                sock.sendall(struct.pack(">I", len(chunk)) + chunk)
            sock.sendall(struct.pack(">I", 0))
            reply = b""
            while not reply.endswith(b"\0"):
                data = sock.recv(4096)
                if not data:
                    break
                reply += data
    except OSError as exc:
        return ScanResult("indisponible", exc.__class__.__name__)
    text = reply.rstrip(b"\0").decode("utf-8", "replace")
    if text.endswith("OK"):
        return ScanResult("sain")
    if "FOUND" in text:
        return ScanResult("infecte", text.split(":", 1)[-1].replace("FOUND", "").strip())
    return ScanResult("indisponible", text[:120])


def ping() -> tuple[bool | None, str]:
    settings = get_settings()
    if not settings.clamav_host:
        return None, "non configure"
    try:
        with socket.create_connection((settings.clamav_host, settings.clamav_port), timeout=3) as sock:
            sock.sendall(b"zPING\0")
            return sock.recv(16).startswith(b"PONG"), f"ClamAV {settings.clamav_host}"
    except OSError as exc:
        return False, f"ClamAV injoignable ({exc.__class__.__name__})"
