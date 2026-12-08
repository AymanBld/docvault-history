"""Lecture directe du texte PDF et OCR Tesseract des pages numerisees."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import pymupdf as fitz
import pytesseract
from PIL import Image

from ..config import get_settings
from .text_utils import clean_ocr_text

log = logging.getLogger("docvault.ocr")
A4_SHORT_SIDE_PT = 595.0


class OCRError(Exception):
    pass


@dataclass
class PageResult:
    number: int
    method: str                       # "natif" | "ocr"
    text: str
    confidence: float | None = None   # 0-100, uniquement pour l'OCR
    strategy: str = ""                # strategie OCR retenue (diagnostic)
    skew: float = 0.0                 # angle de redressement applique


@dataclass
class OCRResult:
    text: str
    pages: list[PageResult]
    method: str                       # "natif" | "ocr" | "mixte"
    confidence: float | None          # moyenne des pages OCR
    langs: str
    page_count: int
    searchable_pdf: bytes | None = None
    searchable_format: str | None = None  # "pdfa" (OCRmyPDF) | "pdf"
    first_page_png: bytes | None = None   # pour l'empreinte perceptuelle (doublons)
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def configure_tesseract() -> None:
    cmd = get_settings().tesseract_cmd
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd


def tesseract_available() -> tuple[bool, str]:
    configure_tesseract()
    try:
        version = str(pytesseract.get_tesseract_version())
        langs = pytesseract.get_languages(config="")
        return True, f"{version} ({'+'.join(sorted(l for l in langs if l != 'osd'))})"
    except Exception as exc:  # binaire absent ou inutilisable
        return False, str(exc)


def resolve_langs(requested: str | None) -> str:
    """Ne garde que les langues reellement installees (evite un echec Tesseract)."""
    requested = (requested or get_settings().ocr_default_langs).strip() or "fra"
    try:
        installed = set(pytesseract.get_languages(config=""))
    except Exception:
        return requested
    keep = list(dict.fromkeys(lang for lang in requested.split("+") if lang in installed))
    if not keep:
        keep = ["fra"] if "fra" in installed else ["eng"]
    return "+".join(keep)


def _ocr_image(img: Image.Image, langs: str, psm: int) -> tuple[str, float | None]:
    """Une seule passe Tesseract : le texte est reconstruit ligne par ligne depuis image_to_data."""
    try:
        data = pytesseract.image_to_data(img, lang=langs, config=f"--oem 1 --psm {psm}",
                                         output_type=pytesseract.Output.DICT, timeout=get_settings().ocr_pass_timeout)
    except RuntimeError as exc:  # delai depasse : lecture abandonnee, une autre strategie prendra le relais
        if "timeout" not in str(exc).lower():
            raise
        log.warning("Passe OCR abandonnee (delai de %s s depasse)", get_settings().ocr_pass_timeout)
        return "", None
    lines: dict[tuple[int, int, int], list[str]] = {}
    confs: list[float] = []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        if not word:
            continue
        conf = float(data["conf"][i])
        if conf >= 0:
            confs.append(conf)
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)

    out: list[str] = []
    previous_block = None
    for (block, _par, _line), words in lines.items():  # dict conserve l'ordre de lecture Tesseract
        if previous_block is not None and block != previous_block:
            out.append("")
        out.append(" ".join(words))
        previous_block = block
    confidence = round(sum(confs) / len(confs), 1) if confs else None
    return "\n".join(out), confidence


def render_dpi(page: "fitz.Page", dpi: int) -> int:
    """Resolution de rendu ramenee a une page A4 : une page geante (photo en 72 dpi) est reduite, une petite
    page (ticket, photo basse resolution) est agrandie jusqu'a 2 x OCR_DPI."""
    short_side = min(page.rect.width, page.rect.height) or A4_SHORT_SIDE_PT
    return int(max(100, min(2 * dpi, dpi * A4_SHORT_SIDE_PT / short_side)))


def _render_page(page: "fitz.Page", dpi: int) -> Image.Image:
    pix = page.get_pixmap(dpi=render_dpi(page, dpi), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


_FR_WORDS = {"le", "la", "les", "des", "du", "et", "est", "une", "pour", "par", "au", "aux", "en", "sur", "ce", "dans"}
_EN_WORDS = {"the", "and", "of", "to", "is", "for", "with", "this", "shall", "by", "be", "are", "from", "on", "as"}


def detect_language(text: str) -> str | None:
    arabic = sum(1 for ch in text if "؀" <= ch <= "ۿ")
    latin = sum(1 for ch in text if ch.isalpha() and ch.isascii())
    total = arabic + latin
    if not total:
        return None
    if arabic / total > 0.7:
        return "ar"
    if arabic / total > 0.15:
        return "mixte"
    words = re.findall(r"[a-z]+", text.lower())
    english = sum(1 for w in words if w in _EN_WORDS)
    french = sum(1 for w in words if w in _FR_WORDS)
    return "en" if english > french else "fr"


def extract_text(pdf_bytes: bytes, langs: str | None = None) -> OCRResult:
    settings = get_settings()
    configure_tesseract()
    languages = resolve_langs(langs)
    pages: list[PageResult] = []
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
            if pdf.needs_pass:
                raise OCRError("PDF protege par mot de passe : impossible de le lire")
            if not pdf.page_count:
                raise OCRError("Le PDF ne contient aucune page")
            page_count = pdf.page_count
            for index in range(min(settings.ocr_max_pages, page_count)):
                page = pdf[index]
                native = page.get_text().strip()
                if len(native) >= settings.ocr_min_native_chars:
                    pages.append(PageResult(index + 1, "natif", native))
                    continue
                text, confidence = _ocr_image(_render_page(page, settings.ocr_dpi), languages, settings.ocr_psm)
                pages.append(PageResult(index + 1, "ocr", text, confidence))
    except OCRError:
        raise
    except Exception as exc:
        raise OCRError(f"Echec de lecture du PDF : {exc}") from exc

    methods = {page.method for page in pages}
    method = next(iter(methods), "natif") if len(methods) <= 1 else "mixte"
    scores = [page.confidence for page in pages if page.confidence is not None]
    confidence = round(sum(scores) / len(scores), 1) if scores else None
    return OCRResult(clean_ocr_text("\n\n".join(page.text for page in pages)), pages, method,
                     confidence, languages, page_count, truncated=page_count > len(pages))
