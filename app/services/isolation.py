"""
Analyse des fichiers dans un processus isole.

Un PDF malveillant ou pathologique (bombe de decompression, structure
recursive...) ne doit jamais faire tomber le serveur web. La lecture PDF +
OCR s'execute donc dans un processus enfant :
  * limite de memoire (RLIMIT_AS) ;
  * delai maximal (le processus est tue s'il le depasse) ;
  * seul le resultat (OCRResult serialisable) revient au processus parent.
"""
from __future__ import annotations

import logging
import multiprocessing as mp

from ..config import get_settings
from .ocr import OCRError, OCRResult, extract_text

log = logging.getLogger("docvault.isolation")


def _child(conn, pdf_bytes: bytes, langs: str, memory_mb: int) -> None:  # pragma: no cover - processus enfant
    try:
        import resource

        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ImportError, ValueError, OSError):
        pass
    try:
        conn.send(("ok", extract_text(pdf_bytes, langs)))
    except OCRError as exc:
        conn.send(("ocr_error", str(exc)))
    except MemoryError:
        conn.send(("ocr_error", "Document trop volumineux a analyser (limite memoire atteinte)"))
    except Exception as exc:  # toute autre erreur reste confinee a l'enfant
        conn.send(("ocr_error", f"Analyse impossible : {exc.__class__.__name__}"))
    finally:
        conn.close()


def extract_text_safely(pdf_bytes: bytes, langs: str) -> OCRResult:
    settings = get_settings()
    if not settings.parser_isolation:
        return extract_text(pdf_bytes, langs)

    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child, args=(child, pdf_bytes, langs, settings.parser_memory_mb), daemon=True)
    process.start()
    child.close()
    try:
        if not parent.poll(settings.parser_timeout):
            raise OCRError(f"Analyse interrompue : delai de {settings.parser_timeout} s depasse")
        try:
            status, payload = parent.recv()
        except EOFError:
            raise OCRError("L'analyse du document a echoue (processus interrompu)")
    finally:
        if process.is_alive():
            process.kill()
        process.join(5)
        parent.close()
    if status != "ok":
        raise OCRError(payload)
    return payload
