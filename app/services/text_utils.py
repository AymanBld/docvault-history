"""Outils de normalisation de texte (francais / arabe) partages par l'OCR, la classification et la recherche."""
from __future__ import annotations

import re
import unicodedata

_WS = re.compile(r"[ \t  ]+")
_MULTI_NL = re.compile(r"\n{3,}")
# Ligatures / variantes courantes produites par l'OCR
_OCR_FIXES = {
    "ﬁ": "fi", "ﬂ": "fl", "’": "'", "‘": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "«": '"', "»": '"',
}
# Normalisation des variantes de lettres arabes (alif, ya, ta marbuta) pour la recherche
_ARABIC_FIXES = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ـ": ""})


def clean_ocr_text(text: str) -> str:
    for src, dst in _OCR_FIXES.items():
        text = text.replace(src, dst)
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return _MULTI_NL.sub("\n\n", "\n".join(lines)).strip()


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalize(text: str | None) -> str:
    """Minuscules, sans accents ni diacritiques arabes, espaces compactes : base de la recherche."""
    if not text:
        return ""
    text = strip_accents(text.lower()).translate(_ARABIC_FIXES)
    return _WS.sub(" ", text.replace("\n", " ")).strip()


def safe_filename(name: str, max_len: int = 120) -> str:
    name = strip_accents(name).replace(" ", "_")
    name = re.sub(r"[^A-Za-z0-9._-]", "", name).strip("._") or "document"
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 5:
        return f"{stem[: max_len - len(ext) - 1]}.{ext.lower()}"
    return name[:max_len]
