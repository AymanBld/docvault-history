"""
Detection et decoupage des PDF contenant plusieurs documents
(ex. : une facture suivie de son bon de livraison, scannes ensemble).

Chaque page est classee individuellement ; les pages consecutives de meme
categorie forment un segment. Une page peu caracteristique (categorie
"autre") est rattachee au segment precedent (page de suite). Si au moins
deux segments sont trouves avec une bonne confiance, l'interface propose
le decoupage ; chaque partie devient un document a part entiere.
"""
from __future__ import annotations

from .classifier import classify

MIN_CONFIDENCE = 0.8


def detect_segments(page_texts: list[str]) -> list[dict]:
    segments: list[dict] = []
    for number, text in enumerate(page_texts, start=1):
        c = classify(text)
        strong = c.category != "autre" and c.confidence >= MIN_CONFIDENCE
        starts_new = strong and (not segments or segments[-1]["categorie"] != c.category)
        if starts_new:
            segments.append({"debut": number, "fin": number, "categorie": c.category, "confiance": c.confidence})
        elif segments:
            segments[-1]["fin"] = number
        else:
            segments.append({"debut": number, "fin": number, "categorie": c.category, "confiance": c.confidence})
    return segments if len([s for s in segments if s["categorie"] != "autre"]) >= 2 else []


def split_pdf(pdf_bytes: bytes, segments: list[dict]) -> list[bytes]:
    import pymupdf as fitz

    parts = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as source:
        for seg in segments:
            out = fitz.open()
            out.insert_pdf(source, from_page=seg["debut"] - 1, to_page=seg["fin"] - 1)
            parts.append(out.tobytes(garbage=3, deflate=True))
            out.close()
    return parts
