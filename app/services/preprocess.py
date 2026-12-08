"""
Pretraitement des images avant OCR (photos et scans de mauvaise qualite).

  * niveaux de gris + contraste automatique ;
  * redressement (deskew) : l'angle qui maximise la variance du profil de
    projection horizontal (lignes de texte bien alignees) est recherche
    entre -6 et +6 degres ;
  * orientation 90 / 180 / 270 degres et ecriture (latine / arabe) via
    l'OSD de Tesseract ;
  * nettoyage des scans pales, bruites ou photographies : filtre median
    (bruit), egalisation du fond (ombres, eclairage inegal), puis
    binarisation d'Otsu. Mesure sur un scan pale et bruite : Tesseract ne
    lisait rien (ou inventait de l'arabe) ; apres nettoyage, confiance 94 %
    en 3,5 s ;
  * seuillage adaptatif (moyenne locale) en dernier recours.
"""
from __future__ import annotations

import logging

import numpy as np
import pytesseract
from PIL import Image, ImageFilter, ImageOps

log = logging.getLogger("docvault.preprocess")


LOW_CONTRAST_RANGE = 100  # ecart papier (mediane) / encre (0,5 % le plus sombre) : en dessous, scan pale / delave


def normalize_image(img: Image.Image) -> Image.Image:
    return ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)


def contrast_range(gray: Image.Image) -> float:
    """Ecart entre le papier et l'encre. Le texte couvre souvent moins de 2 % d'une page : on compare la
    mediane (papier) aux 0,5 % de pixels les plus sombres (encre), sur une image sous-echantillonnee."""
    arr = np.asarray(gray)[::2, ::2]
    paper, ink = np.percentile(arr, [50, 0.5])
    return float(paper - ink)


def is_low_contrast(gray: Image.Image) -> bool:
    return contrast_range(gray) < LOW_CONTRAST_RANGE


def flatten_background(gray: Image.Image) -> Image.Image:
    """Divise l'image par une estimation de son fond (papier) : supprime ombres et degrades d'eclairage."""
    small = gray.resize((max(1, gray.width // 8), max(1, gray.height // 8)), Image.BILINEAR)
    background = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(6)).resize(gray.size, Image.BILINEAR)
    arr = np.asarray(gray, dtype=np.float64)
    bg = np.maximum(np.asarray(background, dtype=np.float64), 1.0)
    return ImageOps.autocontrast(Image.fromarray(np.clip(arr / bg * 255, 0, 255).astype(np.uint8)), cutoff=0.5)


def otsu_threshold(gray: Image.Image) -> Image.Image:
    """Binarisation globale d'Otsu (seuil qui separe au mieux encre et papier)."""
    arr = np.asarray(gray)
    hist = np.bincount(arr.ravel(), minlength=256).astype(np.float64)
    levels = np.arange(256)
    weight_bg = np.cumsum(hist)
    weight_fg = arr.size - weight_bg
    cum_mean = np.cumsum(hist * levels)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean_bg = cum_mean / weight_bg
        mean_fg = (cum_mean[-1] - cum_mean) / weight_fg
        variance = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
    threshold = int(np.nanargmax(np.nan_to_num(variance, nan=-1.0)))
    return Image.fromarray(np.where(arr > threshold, 255, 0).astype(np.uint8))


def clean_scan(gray: Image.Image) -> Image.Image:
    """Nettoyage complet d'un scan degrade : bruit -> fond -> binarisation."""
    return otsu_threshold(flatten_background(gray.filter(ImageFilter.MedianFilter(3))))


def _projection_score(binary: np.ndarray) -> float:
    rows = binary.sum(axis=1).astype(np.float64)
    return float(np.var(rows))


def estimate_skew(gray: Image.Image, max_angle: float = 6.0, step: float = 0.5) -> float:
    """Angle (degres) a appliquer pour redresser le texte."""
    small = gray.copy()
    small.thumbnail((1000, 1000))
    # Encre isolee par seuillage adaptatif : une ombre ou un eclairage inegal (photo) ne fausse pas l'estimation.
    binary = np.asarray(adaptive_threshold(small, window=25, offset=10), dtype=np.uint8)
    ink = Image.fromarray(((binary == 0) * 255).astype(np.uint8))
    best_angle, best_score = 0.0, -1.0
    angle = -max_angle
    while angle <= max_angle + 1e-9:
        rotated = np.asarray(ink.rotate(angle, resample=Image.NEAREST, fillcolor=0)) > 0
        score = _projection_score(rotated)
        if score > best_score:
            best_angle, best_score = angle, score
        angle += step
    # Affinage au quart de degre autour du meilleur angle
    for delta in (-0.25, 0.25):
        rotated = np.asarray(ink.rotate(best_angle + delta, resample=Image.NEAREST, fillcolor=0)) > 0
        score = _projection_score(rotated)
        if score > best_score:
            best_angle, best_score = best_angle + delta, score
    return best_angle


def deskew(gray: Image.Image) -> tuple[Image.Image, float]:
    angle = estimate_skew(gray)
    if abs(angle) < 0.3:
        return gray, 0.0
    return gray.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255), angle


def detect_osd(gray: Image.Image, timeout: int = 30) -> dict:
    """Orientation et ecriture detectees par Tesseract : {"rotate", "orientation_conf", "script", "script_conf"}."""
    small = gray.copy()
    small.thumbnail((1800, 1800))
    try:
        osd = pytesseract.image_to_osd(small, config="--psm 0 -c min_characters_to_try=10",
                                       output_type=pytesseract.Output.DICT, timeout=timeout)
    except Exception:
        return {}
    return {"rotate": int(osd.get("rotate", 0) or 0), "orientation_conf": float(osd.get("orientation_conf", 0) or 0),
            "script": str(osd.get("script", "") or ""), "script_conf": float(osd.get("script_conf", 0) or 0)}


def apply_orientation(gray: Image.Image, osd: dict) -> tuple[Image.Image, int]:
    rotate = osd.get("rotate", 0)
    if rotate and osd.get("orientation_conf", 0) >= 2.0:
        return gray.rotate(-rotate, expand=True, fillcolor=255), rotate
    return gray, 0


def fix_orientation(gray: Image.Image) -> tuple[Image.Image, int]:
    """Rotation 90/180/270 detectee par Tesseract (OSD). Sans effet si l'OSD echoue."""
    return apply_orientation(gray, detect_osd(gray))


def adaptive_threshold(gray: Image.Image, window: int = 41, offset: int = 12) -> Image.Image:
    """Binarisation par moyenne locale (image integrale) : robuste aux ombres."""
    arr = np.asarray(gray, dtype=np.float64)
    pad = window // 2
    padded = np.pad(arr, pad, mode="edge")
    integral = padded.cumsum(axis=0).cumsum(axis=1)
    integral = np.pad(integral, ((1, 0), (1, 0)))
    h, w = arr.shape
    total = (integral[window:window + h, window:window + w] - integral[:h, window:window + w]
             - integral[window:window + h, :w] + integral[:h, :w])
    mean = total / (window * window)
    return Image.fromarray(np.where(arr > mean - offset, 255, 0).astype(np.uint8))


HASH_BITS = 256


def perceptual_hash(img: Image.Image) -> str | None:
    """
    Empreinte perceptuelle (dHash 256 bits) de la ZONE IMPRIMEE de la page : deux scans du meme
    document (bruit, legere rotation, compression differente) ont des empreintes tres proches.
    Retourne None pour une page quasi vide (empreinte trop peu informative pour comparer).
    """
    gray = ImageOps.grayscale(img)
    ink = ImageOps.invert(gray).point(lambda v: 255 if v > 60 else 0)
    box = ink.getbbox()
    if box is None:
        return None
    small = gray.crop(box).resize((17, 16), Image.LANCZOS)
    arr = np.asarray(small, dtype=np.int16)
    bits = (arr[:, 1:] > arr[:, :-1]).flatten()
    if bits.sum() < 24 or bits.sum() > HASH_BITS - 24:
        return None
    value = 0
    for bit in bits:
        value = (value << 1) | int(bit)
    return f"{value:064x}"


def hamming(a: str | None, b: str | None) -> int:
    """Distance entre deux empreintes ; empreintes absentes ou de formats differents : incomparables."""
    if not a or not b or len(a) != len(b):
        return HASH_BITS
    return bin(int(a, 16) ^ int(b, 16)).count("1")
