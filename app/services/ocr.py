"""
Lecture et numerisation des documents (WBS 6.1 / 6.2).

Strategie page par page :
  1. si la page PDF possede une couche texte exploitable (PDF "natif"),
     on lit ce texte directement : rapide et sans perte ;
     Une couche texte "poubelle" (caracteres mal encodes, simple filigrane
     ou mention "Scanned with..." posee sur une image pleine page) n'est pas
     crue : la page est alors lue par OCR ;
  2. sinon (page scannee / photo), la page est rasterisee avec PyMuPDF a une
     resolution adaptee a sa taille (une photo de 1100 px est agrandie, une
     page geante est reduite), puis :
       - l'OSD de Tesseract donne l'orientation (90/180/270) et l'ecriture :
         une page latine est lue en francais + anglais SANS l'arabe (sinon
         Tesseract invente des caracteres arabes sur le bruit), une page
         arabe avec toutes les langues ;
       - pretraitement (gris, contraste, redressement) ; un scan pale est
         directement nettoye (median, fond, Otsu, voir preprocess.py) ;
       - lecture Tesseract (mode `OCR_PSM`, 4 par defaut : lignes de tableaux) ;
       - si la confiance est faible : nettoyage, autre mode de segmentation
         (psm 6), toutes les langues, seuillage adaptatif sont essayes, et la
         meilleure lecture est conservee.
     Chaque passe est limitee dans le temps (`OCR_PASS_TIMEOUT`).

Pour les documents numerises, un PDF "cherchable" (image + texte OCR
invisible) est produit pour l'archive : par OCRmyPDF en PDF/A si
l'outil est installe, sinon par Tesseract directement.

Les images (PNG, JPEG, TIFF...) sont acceptees et converties en PDF.
"""
from __future__ import annotations

import io
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf as fitz
import pytesseract
from PIL import Image, ImageOps

from ..config import get_settings
from . import preprocess
from .text_utils import clean_ocr_text

log = logging.getLogger("docvault.ocr")

SUPPORTED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/tiff", "image/bmp", "image/webp"}
PDF_MAGIC = b"%PDF"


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


def ocrmypdf_available() -> bool:
    return get_settings().use_ocrmypdf and shutil.which("ocrmypdf") is not None


LATIN_LANGS = {"fra", "eng", "deu", "spa", "ita", "por", "nld", "lat"}
A4_SHORT_SIDE_PT = 595.0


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


def to_pdf_bytes(content: bytes, mime_type: str) -> bytes:
    """Convertit une image en PDF ; un PDF est retourne tel quel."""
    if content[:4] == PDF_MAGIC:
        return content
    if mime_type in SUPPORTED_IMAGE_TYPES or mime_type.startswith("image/"):
        try:
            with Image.open(io.BytesIO(content)) as img:
                frames = []
                for i in range(getattr(img, "n_frames", 1)):
                    img.seek(i)
                    frames.append(ImageOps.exif_transpose(img).convert("RGB"))
            buf = io.BytesIO()
            # Resolution choisie pour que la page ait la taille d'une feuille A4 : une photo de telephone en
            # 1100 px sera agrandie au rendu (texte plus lisible), une photo de 4000 px sera reduite.
            short_px = min(frames[0].size)
            resolution = max(72.0, min(600.0, short_px / (A4_SHORT_SIDE_PT / 72)))
            frames[0].save(buf, format="PDF", save_all=True, append_images=frames[1:], resolution=resolution)
            return buf.getvalue()
        except Exception as exc:
            raise OCRError(f"Image illisible : {exc}") from exc
    raise OCRError("Format non pris en charge (PDF ou image attendus)")


# ---------------------------------------------------------------------------
# OCR d'une image
# ---------------------------------------------------------------------------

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


def _score(text: str, confidence: float | None) -> float:
    """Qualite d'une lecture : confiance moyenne ponderee par la quantite de texte reconnu."""
    words = len(text.split())
    return (confidence or 0) * min(1.0, words / 40)


def split_langs(langs: str) -> tuple[str, str | None]:
    """(langues latines, langues completes si l'arabe est demande en plus d'une langue latine, sinon None)."""
    parts = langs.split("+")
    latin = [lang for lang in parts if lang in LATIN_LANGS]
    if "ara" in parts and latin:
        return "+".join(latin), "+".join(["ara"] + latin)
    return langs, None


def _langs_for_page(osd: dict, langs: str) -> tuple[str, str | None]:
    """Langues de la premiere lecture et, le cas echeant, langues a essayer en second recours."""
    latin, full = split_langs(langs)
    if full is None:
        return langs, None
    if osd.get("script") == "Arabic" and osd.get("script_conf", 0) >= 1.0:
        return full, latin
    return latin, full  # ecriture latine ou inconnue : l'arabe n'est essaye qu'en recours


def ocr_page_image(raw: Image.Image, langs: str) -> tuple[str, float | None, str, float, Image.Image]:
    """Retourne (texte, confiance, strategie, angle, image retenue)."""
    settings = get_settings()
    gray = preprocess.normalize_image(raw)
    skew, rotation = 0.0, 0
    low_contrast = settings.ocr_preprocess and preprocess.is_low_contrast(ImageOps.grayscale(raw))
    if low_contrast:
        gray = preprocess.clean_scan(ImageOps.grayscale(raw))
    osd = preprocess.detect_osd(gray) if settings.ocr_preprocess else {}
    if osd:
        gray, rotation = preprocess.apply_orientation(gray, osd)
    if settings.ocr_preprocess:
        gray, skew = preprocess.deskew(gray)
    first_langs, other_langs = _langs_for_page(osd, langs)

    label = "nettoyage" if low_contrast else f"psm{settings.ocr_psm}"
    if rotation:
        label = f"rotation{rotation}+{label}"
    text, conf = _ocr_image(gray, first_langs, settings.ocr_psm)
    best = (text, conf, label, gray)
    if not settings.ocr_preprocess or ((conf or 0) >= settings.ocr_retry_below and len(text.split()) >= 5):
        return best[0], best[1], best[2], skew, best[3]

    def rotated(angle: int) -> Image.Image:
        return gray.rotate(-angle, expand=True, fillcolor=255)

    candidates = []
    suggested = osd.get("rotate", 0) if not rotation else 0
    if suggested:
        # Orientation proposee par l'OSD avec une confiance insuffisante pour l'appliquer d'office
        # (frequent sur les factures : peu de texte continu, beaucoup de tableaux).
        candidates.append((lambda: rotated(suggested), first_langs, settings.ocr_psm, f"rotation{suggested}"))
    if not low_contrast:
        candidates.append((lambda: preprocess.clean_scan(gray), first_langs, settings.ocr_psm, "nettoyage"))
    candidates.append((lambda: gray, first_langs, 6, "psm6"))
    if other_langs:
        candidates.append((lambda: gray, other_langs, settings.ocr_psm, f"langues_{other_langs}"))
    if not rotation:
        for angle in (90, 270, 180):
            if angle != suggested:
                candidates.append((lambda angle=angle: rotated(angle), first_langs, settings.ocr_psm, f"rotation{angle}"))
    for make_image, page_langs, psm, name in candidates:
        if (best[1] or 0) >= settings.ocr_retry_below + 10 and len(best[0].split()) >= 5:
            break  # lecture deja tres bonne : inutile d'essayer les strategies suivantes
        image = make_image()
        t, c = _ocr_image(image, page_langs, psm)
        if _score(t, c) > _score(best[0], best[1]):
            best = (t, c, name, image)
    if (best[1] or 0) < settings.ocr_retry_below:
        # Dernier recours (lent sur une image bruitee) : seuillage adaptatif de l'image nettoyee du bruit.
        image = preprocess.adaptive_threshold(preprocess.flatten_background(gray))
        t, c = _ocr_image(image, first_langs, settings.ocr_psm)
        if _score(t, c) > _score(best[0], best[1]):
            best = (t, c, "seuillage_adaptatif", image)
    return best[0], best[1], best[2], skew, best[3]


# ---------------------------------------------------------------------------
# PDF cherchable
# ---------------------------------------------------------------------------

def _ocrmypdf(pdf_bytes: bytes, langs: str) -> bytes | None:
    """PDF/A cherchable via OCRmyPDF (redressement + rotation). None en cas d'echec."""
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = Path(tmp) / "in.pdf", Path(tmp) / "out.pdf"
        src.write_bytes(pdf_bytes)
        cmd = ["ocrmypdf", "--quiet", "--skip-text", "--rotate-pages", "--deskew", "--output-type", "pdfa",
               "-l", langs, str(src), str(dst)]
        try:
            subprocess.run(cmd, check=True, timeout=get_settings().parser_timeout, capture_output=True)
            return dst.read_bytes()
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("OCRmyPDF indisponible pour ce document (%s)", exc.__class__.__name__)
            return None


# ---------------------------------------------------------------------------
# Point d'entree
# ---------------------------------------------------------------------------

def render_dpi(page: "fitz.Page", dpi: int) -> int:
    """Resolution de rendu ramenee a une page A4 : une page geante (photo en 72 dpi) est reduite, une petite
    page (ticket, photo basse resolution) est agrandie jusqu'a 2 x OCR_DPI."""
    short_side = min(page.rect.width, page.rect.height) or A4_SHORT_SIDE_PT
    return int(max(100, min(2 * dpi, dpi * A4_SHORT_SIDE_PT / short_side)))


def _render_page(page: "fitz.Page", dpi: int) -> Image.Image:
    pix = page.get_pixmap(dpi=render_dpi(page, dpi), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


_TOKEN = re.compile(r"\S+")
_REAL_WORD = re.compile(r"^[^\W\d_]{2,}[.,;:!?)]*$")


def native_text_quality(text: str) -> float:
    """Part (0..1) des mots de la couche texte qui ressemblent a de vrais mots (lettres uniquement)."""
    tokens = _TOKEN.findall(text)
    if not tokens:
        return 0.0
    return sum(1 for t in tokens if _REAL_WORD.match(t)) / len(tokens)


def _image_coverage(page: "fitz.Page") -> float:
    """Part de la page couverte par des images (scan pleine page : ~1)."""
    area = abs(page.rect) or 1.0
    try:
        covered = sum(abs(fitz.Rect(info["bbox"]) & page.rect) for info in page.get_image_info())
    except Exception:
        return 0.0
    return min(1.0, covered / area)


def native_text_is_usable(page: "fitz.Page", native: str, min_chars: int) -> bool:
    """La couche texte suffit-elle ? Non si elle est trop courte, illisible, ou si ce n'est qu'une mention
    posee sur un scan pleine page (ex. "Scanned with CamScanner", filigrane, numero de page)."""
    stripped = native.strip()
    if len(stripped) < min_chars or native_text_quality(stripped) < 0.4:
        return False
    if len(stripped) < 300 and _image_coverage(page) > 0.5:
        return False
    return True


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


def extract_text(pdf_bytes: bytes, langs: str | None = None, build_searchable: bool = True) -> OCRResult:
    settings = get_settings()
    configure_tesseract()
    langs = resolve_langs(langs)

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise OCRError(f"PDF illisible ou corrompu : {exc}") from exc

    if doc.needs_pass:
        raise OCRError("PDF protege par mot de passe : impossible de le lire")
    if doc.page_count == 0:
        raise OCRError("Le PDF ne contient aucune page")

    pages: list[PageResult] = []
    warnings: list[str] = []
    searchable = fitz.open() if build_searchable else None
    any_ocr = False
    page_count = doc.page_count
    limit = min(page_count, settings.ocr_max_pages)
    if page_count > limit:
        warnings.append(f"Seules les {limit} premieres pages sur {page_count} ont ete analysees.")
    first_png = None

    try:
        for index in range(limit):
            page = doc[index]
            if index == 0:
                first_png = page.get_pixmap(dpi=40, colorspace=fitz.csGRAY).tobytes("png")
            native = page.get_text("text") or ""
            if native_text_is_usable(page, native, settings.ocr_min_native_chars):
                pages.append(PageResult(index + 1, "natif", native))
                if searchable is not None:
                    searchable.insert_pdf(doc, from_page=index, to_page=index)
                continue

            any_ocr = True
            try:
                text, conf, strategy, skew, image = ocr_page_image(_render_page(page, settings.ocr_dpi), langs)
            except pytesseract.TesseractNotFoundError as exc:
                raise OCRError("Tesseract n'est pas installe sur le serveur") from exc
            except pytesseract.TesseractError as exc:
                raise OCRError(f"Echec de Tesseract : {exc}") from exc
            extra = native.strip()
            if extra and native_text_quality(extra) >= 0.4 and extra not in text:
                text = f"{text}\n{extra}"  # mention native courte (en-tete, pied de page) conservee en plus de l'OCR
            pages.append(PageResult(index + 1, "ocr", text, conf, strategy, skew))
            if conf is not None and conf < 55:
                warnings.append(f"Page {index + 1} : lecture difficile (confiance {conf} %). Verifiez les metadonnees.")

            if searchable is not None and not ocrmypdf_available():
                try:
                    page_pdf = pytesseract.image_to_pdf_or_hocr(
                        image, lang=langs, extension="pdf", config=f"--psm {settings.ocr_psm}")
                    with fitz.open(stream=page_pdf, filetype="pdf") as ocr_page:
                        searchable.insert_pdf(ocr_page)
                except Exception:  # le PDF cherchable est un bonus, jamais bloquant
                    searchable.insert_pdf(doc, from_page=index, to_page=index)
                    warnings.append(f"PDF cherchable non genere pour la page {index + 1}.")

        searchable_bytes, searchable_format = None, None
        if any_ocr and build_searchable:
            if ocrmypdf_available():
                searchable_bytes = _ocrmypdf(pdf_bytes, langs)
                searchable_format = "pdfa" if searchable_bytes else None
            if searchable_bytes is None and searchable is not None and searchable.page_count:
                searchable_bytes = searchable.tobytes(garbage=3, deflate=True)
                searchable_format = "pdf"
    finally:
        doc.close()
        if searchable is not None:
            searchable.close()

    methods = {p.method for p in pages}
    method = "mixte" if len(methods) > 1 else (methods.pop() if methods else "natif")
    ocr_pages = [p for p in pages if p.method == "ocr" and p.confidence is not None]
    confidence = round(sum(p.confidence for p in ocr_pages) / len(ocr_pages), 1) if ocr_pages else None
    full_text = clean_ocr_text("\n\n".join(p.text for p in pages))

    if not full_text:
        warnings.append("Aucun texte reconnu : document vide, illisible ou de tres faible qualite.")

    return OCRResult(
        text=full_text, pages=pages, method=method, confidence=confidence, langs=langs, page_count=page_count,
        searchable_pdf=searchable_bytes, searchable_format=searchable_format, first_page_png=first_png,
        truncated=page_count > limit, warnings=warnings,
    )
