"""
Geometrie des graphiques SVG (calculee cote serveur, rendue par Jinja).

Regles appliquees (guide de visualisation) : un seul axe, graduations
"rondes" et compactes (0 / 10 k / 20 k), lignes de 2 px, points >= 8 px
avec anneau de la couleur de fond, barres <= 24 px a extremite arrondie
de 4 px ancree sur la ligne de base, grille fine et discrete. Les valeurs
detaillees sont disponibles au survol (info-bulle) et dans un tableau.
"""
from __future__ import annotations

import math


def _nice_step(max_value: float, ticks: int = 4, integer: bool = False) -> float:
    if max_value <= 0:
        return 1.0
    raw = max_value / ticks
    if integer and raw <= 1:
        return 1.0
    magnitude = 10 ** math.floor(math.log10(raw))
    factors = (1, 2, 5, 10) if integer and magnitude < 10 else (1, 2, 2.5, 5, 10)
    for factor in factors:
        if raw <= factor * magnitude:
            return factor * magnitude
    return 10 * magnitude


def compact(value: float) -> str:
    value = float(value)
    for limit, suffix in ((1e9, " Md"), (1e6, " M"), (1e3, " k")):
        if abs(value) >= limit:
            text = f"{value / limit:.1f}".rstrip("0").rstrip(".")
            return text.replace(".", ",") + suffix
    return f"{value:.0f}"


def _axis(max_value: float, top: float, bottom: float, integer: bool = False) -> tuple[float, list[dict]]:
    step = _nice_step(max_value, integer=integer)
    ceiling = step * max(1, math.ceil(max_value / step)) if max_value > 0 else step * 4
    ticks = []
    value = 0.0
    while value <= ceiling + 1e-9:
        y = bottom - (value / ceiling) * (bottom - top)
        ticks.append({"y": round(y, 1), "label": compact(value)})
        value += step
    return ceiling, ticks


def column_chart(labels: list[str], values: list[float], width: int = 720, height: int = 220) -> dict:
    left, right, top, bottom = 40, width - 12, 18, height - 30
    ceiling, ticks = _axis(max(values + [0]), top, bottom, integer=all(float(v).is_integer() for v in values))
    n = max(1, len(values))
    band = (right - left) / n
    bar_w = min(24.0, band * 0.6)
    bars = []
    for i, (label, value) in enumerate(zip(labels, values)):
        x = left + i * band + (band - bar_w) / 2
        h = (value / ceiling) * (bottom - top) if ceiling else 0
        y = bottom - h
        r = min(4.0, h)
        path = (f"M{x:.1f},{bottom} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + bar_w - r:.1f} "
                f"Q{x + bar_w:.1f},{y:.1f} {x + bar_w:.1f},{y + r:.1f} V{bottom} Z") if h > 0 else ""
        bars.append({"path": path, "x": round(x, 1), "w": round(bar_w, 1), "cx": round(x + bar_w / 2, 1),
                     "y": round(y, 1), "label": label, "valeur": value, "hit_x": round(left + i * band, 1),
                     "hit_w": round(band, 1)})
    peak = max(range(len(values)), key=lambda i: values[i]) if values and max(values) > 0 else None
    return {"width": width, "height": height, "left": left, "right": right, "top": top, "bottom": bottom,
            "ticks": ticks, "bars": bars, "pic": peak}
