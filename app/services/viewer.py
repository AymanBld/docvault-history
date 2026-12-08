"""
Visionneuse integree.

* Rendu d'une page en PNG (PyMuPDF) : affichage identique quel que soit le
  navigateur, zoom, navigation page a page.
* Localisation d'une valeur extraite dans le document : la couche texte
  (native, ou OCR via le PDF cherchable) est interrogee et les rectangles
  trouves sont renvoyes en coordonnees relatives (0..1) pour etre surlignes
  par-dessus l'image de la page. L'utilisateur voit ainsi d'ou provient
  chaque metadonnee.
"""
from __future__ import annotations

import re
from datetime import date

import pymupdf as fitz

from ..envelope import AgentError
from ..models import Document
from .ocr import to_pdf_bytes
from .pipeline import read_file

MAX_ZOOM = 3.0


def _pdf(doc: Document, prefer_ocr: bool = False) -> bytes:
    if prefer_ocr:
        try:
            return read_file(doc, version="ocr")
        except AgentError:
            pass
    return to_pdf_bytes(read_file(doc), doc.mime_type)


def page_count(doc: Document) -> int:
    with fitz.open(stream=_pdf(doc), filetype="pdf") as pdf:
        return pdf.page_count


def render_page(doc: Document, number: int, zoom: float = 1.4) -> bytes:
    zoom = max(0.3, min(float(zoom), MAX_ZOOM))
    with fitz.open(stream=_pdf(doc), filetype="pdf") as pdf:
        if not 1 <= number <= pdf.page_count:
            raise AgentError("Page inexistante", 404)
        pix = pdf[number - 1].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        return pix.tobytes("png")


def value_variants(value) -> list[str]:
    """Formes sous lesquelles une valeur peut apparaitre dans le document."""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        number = float(value)
        entier = f"{int(abs(number)):,}"
        dec = f"{abs(number):.2f}".split(".")[1]
        variants = [f"{entier.replace(',', ' ')},{dec}", f"{entier.replace(',', '.')},{dec}",
                    f"{entier},{dec}".replace(",", " ", entier.count(",")), f"{int(abs(number))},{dec}",
                    f"{entier.replace(',', ' ')}", str(int(abs(number)))]
        if not number.is_integer():
            variants.insert(0, f"{abs(number):.2f}".replace(".", ","))
        return list(dict.fromkeys(v for v in variants if len(v) >= 2))
    text = str(value).strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", text)
    if m:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return [d.strftime("%d/%m/%Y"), d.strftime("%d-%m-%Y"), d.strftime("%d.%m.%Y"), text]
    if len(text) > 60:
        text = text[:60]
    return [text] if len(text) >= 2 else []


def locate(doc: Document, value) -> list[dict]:
    variants = value_variants(value)
    if not variants:
        return []
    hits: list[dict] = []
    with fitz.open(stream=_pdf(doc, prefer_ocr=True), filetype="pdf") as pdf:
        for variant in variants:
            for index, page in enumerate(pdf):
                width, height = page.rect.width, page.rect.height
                for rect in page.search_for(variant)[:10]:
                    hits.append({"page": index + 1, "x": rect.x0 / width, "y": rect.y0 / height,
                                 "l": rect.width / width, "h": rect.height / height})
            if hits:
                break
    return hits[:20]
