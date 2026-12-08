"""
Montants en dinars algeriens : lecture des formats courants et conversion
en toutes lettres (le decret executif 05-468 exige le total TTC "libelle
en chiffres et en lettres" sur la facture).
"""
from __future__ import annotations

import re

AMOUNT_PATTERN = r"(\d{1,3}(?:[ .  ']\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"


def parse_amount(raw: str | None) -> float | None:
    """'1 234 567,89' | '1.234.567,89' | '1,234,567.89' | '45000' -> float."""
    if not raw:
        return None
    s = re.sub(r"[\s  ']", "", raw.strip())
    s = re.sub(r"[^\d.,]", "", s)
    if not s or not any(ch.isdigit() for ch in s):
        return None
    if "," in s and "." in s:
        decimal = "," if s.rfind(",") > s.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        s = s.replace(thousands, "").replace(decimal, ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = f"{head.replace(',', '')}.{tail}" if len(tail) in (1, 2) else s.replace(",", "")
    elif "." in s:
        head, _, tail = s.rpartition(".")
        s = f"{head.replace('.', '')}.{tail}" if len(tail) in (1, 2) else s.replace(".", "")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def format_dzd(value: float | None) -> str:
    if value is None:
        return "-"
    entier, decimales = f"{value:,.2f}".split(".")
    return f"{entier.replace(',', ' ')},{decimales} DA"


_UNITS = ["zero", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix",
          "onze", "douze", "treize", "quatorze", "quinze", "seize"]
_TENS = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}


def _below_100(n: int) -> str:
    if n <= 16:
        return _UNITS[n]
    if n < 20:
        return "dix-" + _UNITS[n - 10]
    tens, unit = divmod(n, 10)
    if tens in (7, 9):  # soixante-dix..., quatre-vingt-dix...
        base = "soixante" if tens == 7 else "quatre-vingt"
        rest = n - (60 if tens == 7 else 80)
        joiner = " et " if (tens == 7 and rest == 11) else "-"
        return f"{base}{joiner}{_below_100(rest)}"
    if tens == 8:
        return "quatre-vingts" if unit == 0 else f"quatre-vingt-{_UNITS[unit]}"
    word = _TENS[tens]
    if unit == 0:
        return word
    if unit == 1:
        return f"{word} et un"
    return f"{word}-{_UNITS[unit]}"


def _below_1000(n: int) -> str:
    hundreds, rest = divmod(n, 100)
    parts = []
    if hundreds:
        if hundreds == 1:
            parts.append("cent")
        else:
            parts.append(f"{_UNITS[hundreds]} cent" + ("s" if rest == 0 else ""))
    if rest:
        parts.append(_below_100(rest))
    return " ".join(parts) if parts else "zero"


def int_to_words_fr(n: int) -> str:
    if n == 0:
        return "zero"
    chunks = [(10**9, "milliard"), (10**6, "million"), (1000, "mille")]
    words = []
    for value, name in chunks:
        count, n = divmod(n, value)
        if not count:
            continue
        if name == "mille":
            # "cent" et "vingt" restent invariables devant "mille" (deux cent mille).
            prefix = _below_1000(count)
            if prefix.endswith(("cents", "vingts")):
                prefix = prefix[:-1]
            words.append("mille" if count == 1 else f"{prefix} mille")
        else:
            words.append(f"{_below_1000(count)} {name}{'s' if count > 1 else ''}")
    if n:
        words.append(_below_1000(n))
    return " ".join(words)


def amount_to_words_dzd(value: float) -> str:
    dinars = int(round(value * 100)) // 100
    centimes = int(round(value * 100)) % 100
    text = f"{int_to_words_fr(dinars)} dinar{'s' if dinars > 1 else ''} algerien{'s' if dinars > 1 else ''}"
    if centimes:
        text += f" et {int_to_words_fr(centimes)} centime{'s' if centimes > 1 else ''}"
    return text


_IGNORED_WORDS = {"et", "de", "dinars", "dinar", "algeriens", "algerien", "da", "dzd", "zero", "seulement",
                  "toutes", "taxes", "comprises", "ttc", "la", "somme"}


def _word_tokens(text: str) -> list[str]:
    from .text_utils import normalize

    tokens = re.findall(r"[a-z]+", normalize(text))
    # La partie entiere precede le mot "dinar(s)" ; a defaut, on coupe avant les centimes.
    cut = next((i for i, t in enumerate(tokens) if t.startswith("dinar")),
               next((i for i, t in enumerate(tokens) if t.startswith("centime")), len(tokens)))
    return [t.rstrip("s") for t in tokens[:cut] if t not in _IGNORED_WORDS]


def words_match_amount(words: str, value: float) -> bool:
    """Compare (partie entiere) le montant en lettres lu sur le document au montant en chiffres."""
    expected = _word_tokens(int_to_words_fr(int(value)))
    found = _word_tokens(words)
    return bool(found) and found == expected
