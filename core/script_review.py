"""Read-only review of explicitly monolingual speech before text corrections."""
import math
import re
import unicodedata
from typing import Any

from .language_prior import normalize_whisper_language

_EXPECTED = {
    **dict.fromkeys(("fa", "ar", "ur"), ("ARABIC",)),
    **dict.fromkeys(("en", "vi", "da", "lt", "sk"), ("LATIN",)),
    "th": ("THAI",), "hi": ("DEVANAGARI",), "ko": ("HANGUL",),
    "ja": ("KANA", "HAN"), "zh": ("HAN",), "yue": ("HAN",),
}


def _language(tag: object) -> str | None:
    # The decoder accepts lists of hints. Here we need a single unambiguous tag.
    if not isinstance(tag, str) or not re.fullmatch(
        r"[a-z]{2,3}(?:[-_](?:hans|hant))?(?:[-_](?:[a-z]{2}|[0-9]{3}))?", tag.strip(), re.I | re.ASCII
    ):
        return None
    code = normalize_whisper_language(tag)
    if code not in ("zh", "yue") and re.search("hans|hant", tag, re.I):
        return None
    return code


def _script(letter: str) -> str:
    name = unicodedata.name(letter, "").removeprefix("HALFWIDTH ").removeprefix("FULLWIDTH ")
    if name.startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")):
        return "HAN"
    if name.startswith(("HIRAGANA ", "KATAKANA ", "KATAKANA-HIRAGANA ")):
        return "KANA"
    return name.partition(" ")[0]


def unexpected_script(language: str | None, rows: list[dict[str, Any]]) -> float | None:
    """Return the first failing block's start. A later language switch vetoes the file."""
    code = _language(language)
    if not code or code not in _EXPECTED:
        return None
    expected = _EXPECTED[code]
    if any(row.get("translation") or (row.get("language") and _language(row["language"]) != code)
           for row in rows):
        return None
    total = matched = 0
    start = 0.0
    for row in rows:
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if not total:
            value = row.get("start")
            if not isinstance(value, (float, int)) or value < 0 or not math.isfinite(value):
                return None
            start = value
        for letter in text:
            if letter.isalpha():
                script = _script(letter)
                weight = 3 if script in ("HAN", "KANA", "HANGUL") else 1
                total += weight
                if script in expected:
                    matched += weight
        if total >= 300:
            if matched * 10 < total:
                return start
            total = matched = 0
    return None
