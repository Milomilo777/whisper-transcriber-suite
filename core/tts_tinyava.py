"""Offline Persian and English speech. Powered by tiny-ava (Mehdi Allahyari / OncillaAI).

https://huggingface.co/mehdi-hf/tiny-ava
Python port of demo/worker.js with number expansion and bounded inference.
See THIRD_PARTY_NOTICES.md for credits and licences.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import logging
import re
import tempfile
import threading
import time
import unicodedata
import wave
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from . import synthetic_audio

logger = logging.getLogger(__name__)
RATE = 24000
DEFAULT_VOICE = "mana"
APPROX_DOWNLOAD_MB = 46
_REVISION = "3640815e1b1b428421b48f4a4b760e678f27dd39"
_ASSETS = "188fd27c7df8a3672f06ccc172885916256b87e6"
VERSION = f"{_REVISION}-{_ASSETS}-frontend5"
_HF = f"https://huggingface.co/mehdi-hf/tiny-ava/resolve/{_REVISION}"
_GH = f"https://raw.githubusercontent.com/mallahyari/tiny-ava/{_ASSETS}"
FILES = {
    "g2p_decoder.onnx": (f"{_GH}/demo/assets/g2p/g2p_decoder.onnx", 5305604,
                        "8d6635098a78d9c3c6af4fb0d01f7b6a5f3d4396fc10b0e61959b384c237a4bc"),
    "g2p_encoder.onnx": (f"{_GH}/demo/assets/g2p/g2p_encoder.onnx", 3459754,
                        "aa22db88525e657f1c1d44ba55ebb1e7e08d8693dcc6a5a22a5c053b518a600f"),
    "lexicon_en.tsv": (f"{_GH}/demo/assets/lexicon_en.tsv", 3454357,
                        "3fc930345c6b3cabc533981c4b212fa309eec83913fcdbd42919338270d64b06"),
    "tiny-ava-v2.json": (f"{_HF}/onnx/tiny-ava-v2.json", 1146,
                        "a7dbdd2752ca4052431d2bd4bfb710f0decc8095b435c78893f8a0f64e70ea8c"),
    "tiny-ava-v2.onnx": (f"{_HF}/onnx/tiny-ava-v2.onnx", 36034045,
                        "ee49d4f51882cd7acbcd28ce7ace570e47897018d03db410b6b883bcc818bed2"),
}


@dataclass(frozen=True)
class Voice:
    sid: int
    key: str
    language: str

    @property
    def label(self) -> str:
        return f"{self.key.title()} — {self.language}"


VOICES = (Voice(2, "mana", "Persian"), Voice(0, "parisa", "Persian"), Voice(3, "maya", "US English"))


def voice_by_key(key: str) -> Voice:
    return next((v for v in VOICES if v.key == key), VOICES[0])


def model_dir() -> Path:
    from . import config, hub

    settings = config.read_local_config_for_switches() or {}
    folder = settings.get("hub_folder") or hub.default_hub_folder()
    return hub.model_folder_for(folder, "models--mehdi-hf--tiny-ava") / _REVISION


def files_present() -> bool:
    """Cheap picker status. Verify actual bytes off the Tk thread before use."""
    try:
        root = model_dir()
        return all((root / name).stat().st_size == size for name, (_, size, _) in FILES.items())
    except OSError:
        return False


def _valid(path: Path, size: int, digest: str) -> bool:
    try:
        st = path.stat()
        return st.st_size == size and synthetic_audio.sha256_file(path) == digest
    except OSError:
        return False


def is_downloaded() -> bool:
    return _verified(model_dir())


def _verified(root: Path) -> bool:
    return all(_valid(root / name, size, digest) for name, (_, size, digest) in FILES.items())


def _check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise RuntimeError("Cancelled.")


def download(progress_cb: Callable[[int, int], None] | None = None,
             cancel_event: threading.Event | None = None) -> Path:
    """Keep verified files across retries. Publish each new file atomically."""
    import requests

    from . import offline, optional_deps
    from .storage import ensure_directory

    root = model_dir()
    _check_cancel(cancel_event)
    if _verified(root):
        return root
    offline.require_online("downloading the tiny-ava voice model")
    ensure_directory(root)
    total = sum(size for _, size, _ in FILES.values())
    done = 0
    with optional_deps._extras_file_lock(str(root), cancel_event, 600, logger.info, strict=True) as locked:
        _check_cancel(cancel_event)
        if not locked:
            raise RuntimeError("Could not lock the tiny-ava model folder.")
        for name, (url, size, digest) in FILES.items():
            _check_cancel(cancel_event)
            target = root / name
            if _valid(target, size, digest):
                done += size
                continue
            offline.require_online("downloading the tiny-ava voice model")
            with tempfile.TemporaryDirectory(dir=root) as stage:
                part = Path(stage) / name
                received = 0
                sha = hashlib.sha256()
                with requests.get(url, stream=True, timeout=(10, 60)) as response, part.open("wb") as f:
                    response.raise_for_status()
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        _check_cancel(cancel_event)
                        received += len(chunk)
                        if received > size:
                            raise ValueError(f"Oversized tiny-ava file: {name}")
                        sha.update(chunk)
                        f.write(chunk)
                        if progress_cb:
                            progress_cb(done + received, total)
                _check_cancel(cancel_event)
                if received != size or sha.hexdigest() != digest:
                    raise ValueError(f"Failed to verify tiny-ava file: {name}")
                from .verified_download import replace_with_retry

                replace_with_retry(part, target, check_cancel=lambda: _check_cancel(cancel_event))
            done += size
    return root


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — inventory and text normalization
SYMBOLS = """<pad> <bos> <eos> <sp> <unk> , . ? ! ; : " ' ( ) — …
p b t d k ɡ f v θ ð s z ʃ ʒ h m n ŋ l ɹ j w tʃ dʒ ɾ ʔ q x r
ə ɐ ɚ ᵻ ɪ i iː ɛ æ ʌ ɑː ɔ ɔː ʊ uː ɜː eɪ aɪ ɔɪ oʊ aʊ iə oː
ɑːɹ ɔːɹ oːɹ ɪɹ ɛɹ ʊɹ aɪɚ aɪə əl n̩ a e o u ɑ""".split()
ID = {s: i for i, s in enumerate(SYMBOLS)}
PHONES = set(SYMBOLS[17:])
VOWELS = set(SYMBOLS[46:])
FOLD = str.maketrans("يىكةۀأإٱ\xa0،؟؛«»‘’“”–―", "ییکههااا ,?;\"\"''\"\"——",
                     "ـ\u200b\u200d\ufeff")


# ECMAScript whitespace differs from Python for NEL, FEFF and four controls.
WS = r"[\t-\r \xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]"


def compact(s):
    return re.sub(WS + "+", " ", s).strip(" ")


def normalize(text):
    s = unicodedata.normalize("NFC", text).translate(FOLD)
    s = re.sub(r"[\u064b-\u064d\u0652-\u065f\u0670]", "", s)
    s = re.sub(r"-{2,}|" + WS + "-" + WS, "—", re.sub(r"\.{3,}", "…", s))
    s = re.sub(WS + r"+\u200c|\u200c" + WS + "+", " ", re.sub("\u200c+", "\u200c", s))
    return compact(s)


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — PersianTextNormalizer
ONES = "صفر یک دو سه چهار پنج شش هفت هشت نه".split()
TEENS = "ده یازده دوازده سیزده چهارده پانزده شانزده هفده هجده نوزده".split()
TENS = "_ ده بیست سی چهل پنجاه شصت هفتاد هشتاد نود".split()
HUNDREDS = "_ صد دویست سیصد چهارصد پانصد ششصد هفتصد هشتصد نهصد".split()
READABLE_SCRIPTS = frozenset({"LATIN", "ARABIC"})
DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def number(n: int) -> str:
    if n < 10:
        return ONES[n]
    if n < 20:
        return TEENS[n - 10]
    for scale, label in ((10**9, "میلیارد"), (10**6, "میلیون"), (1000, "هزار"),
                         (100, ""), (10, "")):
        if n >= scale:
            qty, rest = divmod(n, scale)
            if label:
                first = label if n // scale == 1 and scale == 1000 else number(qty) + " " + label
            else:
                first = (TENS if scale == 10 else HUNDREDS)[qty]
            return first + (" و " + number(rest) if rest else "")
    raise ValueError("Expected a non-negative integer")


def _by_digit(value: str) -> bool:
    """A leading zero (007, a phone number, a code) or a huge number is not an amount."""
    return len(value) > 12 or len(value) > 1 and value.startswith("0")


def _digits(value: str) -> str:
    if len(value) > 12:
        return " ".join(ONES[int(d)] for d in value)
    return number(int(value))


_NUMBER_WORDS = r"(?i:thousand|million|billion|trillion|\u0647\u0632\u0627\u0631|\u0645\u06cc\u0644\u06cc\u0648\u0646|\u0645\u06cc\u0644\u06cc\u0627\u0631\u062f)"
# (Persian, English one, English many). The voices have no sound for these signs.
_CURRENCY = {"$": ("دلار", "dollar", "dollars"), "€": ("یورو", "euro", "euros"),
             "£": ("پوند", "pound", "pounds"), "¥": ("ین", "yen", "yen"),
             "₹": ("روپیه", "rupee", "rupees"), "﷼": ("ریال", "rial", "rials")}
_SIGNS = {"-": ("منفی", "minus"), "\u2212": ("منفی", "minus"), "+": ("به علاوه", "plus"), "=": ("مساوی", "equals"),
          "#": ("شماره", "number"), "№": ("شماره", "number"), "&": ("و", "and"), "@": ("ات", "at"),
          "%": ("درصد", "percent"), "٪": ("درصد", "percent")}
_CUR = "[" + re.escape("".join(_CURRENCY)) + "]"
_PRICE_SPACE = r"[ \t\xa0\u202f]?"
_CURRENCY_GAP = re.compile(
    r"(?<=" + _CUR + r")[\xa0\u202f](?=[-\u2212]?[0-9])|(?<=[0-9])[\xa0\u202f](?=" + _CUR + r")"
)
_COMMA_PRICE = re.compile(
    r"(?:(?P<sign>" + _CUR + r")" + _PRICE_SPACE + r"(?P<amount>[-\u2212]?[0-9]+,[0-9]{1,2})(?![0-9])"
    r"|(?<![0-9.,])(?P<value>[0-9]+,[0-9]{1,2})" + _PRICE_SPACE + r"(?P<unit>" + _CUR + r")(?![ \t]?[-\u2212]?[0-9]))"
)


_UNIT = (
    r"(?:[%٪°]|(?:mg|kg|g|µg|μg|ml|mL|L|l|mm|cm|m|km|Hz|kHz|W|kW|V|ms|s|"
    r"درجه|گرم|کیلوگرم|متر|لیتر|درصد|میلی‌گرم)\b)"
)

# Require a currency cue so phone numbers and separate values stay separate.
_GROUPED = r"[1-9][0-9]{0,2}(?:[ \xa0\u202f][0-9]{3}){1,3}(?:[.,٫][0-9]+)?"
_SPACE_PRICE = re.compile(
    _CUR + _PRICE_SPACE + r"[-\u2212]?" + _GROUPED + r"(?![\w%٪°]|[.,٫:/–\- \xa0\u202f][0-9])"
    r"(?![ \t\xa0\u202f]" + _UNIT + r")"
    r"|(?<![0-9.,٫])(?<![0-9][ \xa0\u202f])" + _GROUPED + _PRICE_SPACE + _CUR + r"(?![ \t]?[-\u2212]?[0-9])"
)


# Only short fractions with an explicit unit. Never start inside a list or version.
_COMMA_MEASURE = re.compile(
    r"(?<![\w.,٫])([0-9]+),([0-9]{1,2})([ \t\xa0\u202f]?)"
    r"(?=" + _UNIT + r")"
)


# Put mathematical minus in the existing unary sign context. Leave hyphens alone.
_MATH_MINUS = re.compile(
    r"(?:(?P<binary>(?<=[0-9]))|(?<![^\s(\[{«“\"=:])|(?<=" + _CUR + r"))"
    r"−[ \t\xa0\u202f]*(?:(" + _CUR + r")" + _PRICE_SPACE + r")?(?=[.٫]?[0-9])"
)


def _localized(text: str) -> str:
    text = _CURRENCY_GAP.sub(" ", text)
    text = _MATH_MINUS.sub(lambda m: (" −" if m["binary"] is not None else "−") + (m[2] or ""), text)
    text = _SPACE_PRICE.sub(lambda m: "".join(m[0].split()), text)
    return _COMMA_MEASURE.sub(lambda m: m[1] + "." + m[2] + (" " if m[3] else ""), text)


def price_version(text: str) -> str:
    """Separate cached speech when localized number readings change."""
    digits = text.translate(DIGITS)
    if _CURRENCY_GAP.search(digits):
        return VERSION + "-currency-gap"
    if _localized(digits) != digits:
        return VERSION + "-localized"
    return VERSION + "-cents" if "," in text and _COMMA_PRICE.search(digits) else VERSION


_HALF = r"(?i:[ap]\.m\.|[ap]m)(?![^\W\d_])"
_SUFFIXES = ("clock_half", "half", "times", "ordinal", "scale")
_SCALES = {"k": ("هزار", "thousand"), "m": ("میلیون", "million"),
           "b": ("میلیارد", "billion"), "bn": ("میلیارد", "billion")}
_ORDINALS = {"one": "first", "two": "second", "three": "third", "five": "fifth",
             "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
# A line's "1." is a list number, not the end of a sentence.
_SENTENCE_END = re.compile(r"(?m)(?P<list>^[ \t]*[0-9]+\.)|[.!?؟…]+(?=[\s\"”’»)\]]|$)|\n")
# M denotes molarity before common solutes. Keep the match case-sensitive.
_SOLUTE = r"[ \t]+(?:NaCl|KCl|HCl|NaOH|KOH|H2SO4|HNO3|CaCl2|MgCl2|glucose|solution|buffer)\b"
_NUMERIC = re.compile(
    # A minus is a sign, not a range ("5-10"), a list dash ("- 4") or a name ("F-16").
    r"(?P<op>(?<![^\s(\[{\u00ab\"\u201c=:])[-\u2212](?=" + _CUR + r"?[0-9])"
    r"|(?<!\+)\+(?=[ \t]?" + _CUR + r"?[0-9])|(?:(?<=[0-9])|(?<=[0-9] ))\+(?!\+)"
    r"|(?<![=<>!])=(?=[ \t]?[-\u2212+]?" + _CUR + r"?[0-9])|(?:(?<=[0-9])|(?<=[0-9] ))=(?!=)"
    r"|(?<![^\s(\[\u00ab\"\u201c])#(?=[0-9])|№(?:[ \t]?(?=[0-9]))"
    r"|&|@|(?<![0-9])(?<![0-9] )[%٪](?![0-9]))"
    r"|(?P<date>[0-9]+/[0-9]+/[0-9]+|(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9]))"
    r"|(?P<ratio>(?<![\w/.])[0-9]+/[0-9]+(?![\w/]|\.\w))"
    r"|(?P<clock>[0-9]{1,2}:[0-9]{2})(?:[ \t]?(?P<clock_half>" + _HALF + r"))?"
    r"|(?:(?P<cur>" + _CUR + r")[ \t]?(?P<negative>[-\u2212])?|(?<![0-9])(?<![0-9] )(?P<prefix>[%٪]))?"
    r"(?P<whole>[0-9]{1,3}(?:[,٬][0-9]{3})+|[0-9]+)"
    r"(?:[.٫](?P<fraction>[0-9]+))?(?P<percent>[ \t]*[%٪])?"
    r"(?P<degree>[ \t]?°(?:[ \t]?[CF](?![^\W\d_]))?)?"
    # Allow uppercase M after a decimal too: "room 5B" and "4K" are names.
    r"(?:[ \t]?(?P<half>" + _HALF + r")|(?P<times>x(?![^\W\d_]|[0-9]))|(?P<ordinal>(?:st|nd|rd|th)(?![^\W\d_]))"
    r"|(?P<scale>(?(cur)(?:bn|[kKmMbB])|(?(fraction)(?:k|M(?!\.\w|" + _SOLUTE + r"))|k))(?![^\W\d_]|[0-9])))?"
    r"(?P<magnitude>[ \t]" + _NUMBER_WORDS + r"(?!\w))?"
    r"(?(cur)|(?P<after>[ \t]?" + _CUR + r"(?![ \t]?[-\u2212]?[0-9]))?)"
)
_UNIT_LETTER = re.compile(r"°[ \t]?([CF])(?![^\W\d_])")
# One run of letters of either language; group 1 is Persian.
_LETTER_RUN = re.compile("([" + "".join(
    ch for block in (range(0x600, 0x700), range(0x750, 0x780), range(0xFB50, 0xFE00), range(0xFE70, 0xFF00))
    for ch in map(chr, block) if ch.isalpha()) + "]+)|[A-Za-z]+")




EN_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
           "sixteen seventeen eighteen nineteen").split()
EN_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def english_number(n: int) -> str:
    if n < 20:
        return EN_ONES[n]
    if n < 100:
        tens, rest = divmod(n, 10)
        return EN_TENS[tens] + (" " + EN_ONES[rest] if rest else "")
    for scale, label in ((10**9, "billion"), (10**6, "million"), (1000, "thousand"), (100, "hundred")):
        if n >= scale:
            qty, rest = divmod(n, scale)
            return english_number(qty) + " " + label + (" " + english_number(rest) if rest else "")
    raise ValueError("Expected a non-negative integer")


_LATIN = re.compile("[A-Za-z]")

# A split archive suffix like .001 needs a file cue; .001 alone is a decimal.
_LEADING_DECIMAL = re.compile(
    r"(?P<extension>\.(?:7z|3gp|3g2)\b(?:[ \t]+\.[0-9]{3}\b)?"
    r"|\b(?:suffix|extension|archive)[ \t]+\.[0-9]{3}\b"
    r"|(?<!\S)\.[0-9]{3}[ \t]+(?:files?|archives?|extensions?|suffix)\b)"
    r"|(?<![\w.])[.٫](?=[0-9]+(?![0-9]|\.\w))", re.IGNORECASE)


def numbers(text: str, voice_key: str = DEFAULT_VOICE) -> str:
    """Expand before splitting so even a date across a piece boundary survives.

    Each number and sign takes the language of the nearest letter in its own sentence, before it,
    else after it. A sentence without letters takes the nearest one outside it. A text without
    letters is English when a number has a suffix ("7am", "1st"), else in the language of the voice.
    """
    text = _localized(text.translate(DIGITS))
    # Normalize before matching currency and signs. Keep dotted names and ellipses intact.
    text = _LEADING_DECIMAL.sub(lambda m: m["extension"] or "0.", text)
    text = re.sub(r"(?<![\w.])([0-9]{1,3}(?:\.[0-9]{3})+),([0-9]+)(?![0-9]|\.\w)",
                  lambda m: m[1].replace(".", "") + "." + m[2], text)
    text = _COMMA_PRICE.sub(lambda m: (m["sign"] or "") + (m["amount"] or m["value"]).replace(",", ".")
                            + (m["unit"] or ""), text)
    # The C of "25°C" and the letters of "10am" say nothing about the language.
    skip = {m.start(1) for m in _UNIT_LETTER.finditer(text)}
    suffixes = {i for m in _NUMERIC.finditer(text) for name in _SUFFIXES for i in range(*m.span(name))}
    skip |= suffixes
    runs = [run for run in _LETTER_RUN.finditer(text) if run.start() not in skip]
    where = [run.start() for run in runs]
    persian = [run.lastindex == 1 for run in runs]
    ends = [m.end() for m in _SENTENCE_END.finditer(text) if not m["list"]]
    otherwise_persian = not suffixes and voice_by_key(voice_key).language == "Persian"

    def speak(m: re.Match[str]) -> str:
        at = bisect.bisect_left(where, m.start())
        here = bisect.bisect_right(ends, m.start())
        near = next((i for i in (at - 1, at)
                     if 0 <= i < len(where) and bisect.bisect_right(ends, where[i]) == here), at - 1 if at else 0)
        fa = persian[near] if where else otherwise_persian
        following = m.string[m.end():m.end() + 1]
        if m["op"]:
            phrase = _SIGNS[m["op"][0]][0 if fa else 1]
        else:
            phrase = (_persian_amount if fa else _english_amount)(m)
        left = " " if m.start() and m.string[m.start()-1].isalnum() else ""
        right = " " if following.isalnum() or (m["op"] and following in _CURRENCY) else ""
        return left + phrase + right

    return _NUMERIC.sub(speak, text)


def _persian_amount(m: re.Match[str]) -> str:
    if m["ratio"]:
        return " روی ".join(map(_digits, m[0].split("/")))
    if m["date"]:
        return "، ".join(map(_digits, re.split("[/-]", m[0])))
    if m["clock"]:
        h, minute = map(int, m["clock"].split(":"))
        half = f' {m["clock_half"]}' if m["clock_half"] else ""
        return number(h) + (f" و {number(minute)} دقیقه" if minute else "") + half
    whole = m["whole"].replace(",", "").replace("٬", "")
    phrase = " ".join(ONES[int(d)] for d in whole) if _by_digit(whole) else _digits(whole)
    if frac := m["fraction"]:
        # Read each fractional digit to retain leading and trailing zeroes.
        phrase += " ممیز " + " ".join(ONES[int(d)] for d in frac)
    if m["negative"]:
        phrase = "منفی " + phrase
    if m["percent"] or m["prefix"]:
        phrase += " درصد"
    if degree := m["degree"]:
        phrase += " درجه" + {"C": " سانتی‌گراد", "F": " فارنهایت"}.get(degree[-1], "")
    if scale := m["scale"]:
        phrase += " " + _SCALES[scale.lower()][0]
    if m["times"]:
        phrase += " برابر"
    for name in ("half", "ordinal"):
        if m[name]:
            phrase += " " + m[name]
    phrase += m["magnitude"] or ""
    if sign := m["cur"] or (m["after"] or "").strip():
        phrase += " " + _CURRENCY[sign][0]
    return phrase


def _english_amount(m: re.Match[str]) -> str:
    def spell(value: str) -> str:
        return " ".join(EN_ONES[int(d)] for d in value)

    def say(value: str) -> str:
        return spell(value) if len(value) > 12 else english_number(int(value))

    def half_day(value: str) -> str:
        # Its full stop may also have ended the sentence.
        stop = value.endswith(".") and re.match(r"\s*$|\s+[A-Z]", m.string[m.end():])
        return (" ayem" if value[0] in "aA" else " peeem") + ("." if stop else "")

    if m["ratio"]:
        return " over ".join(map(say, m[0].split("/")))
    if m["date"]:
        return ", ".join(map(say, re.split("[/-]", m[0])))
    if m["clock"]:
        h, minute = map(int, m["clock"].split(":"))
        half = m["clock_half"]
        if minute:
            phrase = say(str(h)) + (" oh " if minute < 10 else " ") + say(str(minute))
        else:
            phrase = say(str(h)) + ("" if half else " o'clock")
        return phrase + (half_day(half) if half else "")
    whole = m["whole"].replace(",", "").replace("٬", "")
    phrase = spell(whole) if _by_digit(whole) else say(whole)
    if frac := m["fraction"]:
        phrase += " point " + " ".join(EN_ONES[int(d)] for d in frac)
    one = whole == "1" and not (m["fraction"] or m["magnitude"] or m["scale"])
    if m["negative"]:
        phrase = "minus " + phrase
    if m["percent"] or m["prefix"]:
        phrase += " percent"
    if degree := m["degree"]:
        phrase += (" degree" if one else " degrees") + {"C": " Celsius", "F": " Fahrenheit"}.get(degree[-1], "")
    if m["ordinal"]:
        head, _, last = phrase.rpartition(" ")
        last = _ORDINALS.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")
        phrase = f"{head} {last}".strip()
    if scale := m["scale"]:
        phrase += " " + _SCALES[scale.lower()][1]
    if m["times"]:
        phrase += " times"
    phrase += m["magnitude"] or ""
    if sign := m["cur"] or (m["after"] or "").strip():
        phrase += " " + _CURRENCY[sign][1 if one else 2]
    if m["half"]:
        phrase += half_day(m["half"])
    return phrase


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — punctuation and language spans
def chunks(s):
    start = 0
    for i, c in enumerate(s):
        if c not in SYMBOLS[5:17]:
            continue
        pair = s[i-1:i] + s[i+1:i+2]
        if (c == "'" and re.fullmatch("[A-Za-z0-9]{2}", pair)) or (
                c in ".,:" and re.fullmatch("[0-9]{2}", pair)):
            continue
        if value := s[start:i].strip(" "):
            yield False, value
        yield True, c
        start = i + 1
    if value := s[start:].strip(" "):
        yield False, value


def spans(s):
    fa = re.compile("[\u0600-\u06ff]").search
    en = re.compile("[A-Za-z]").search
    if not fa(s) or not en(s):
        return [("en" if en(s) else "fa", s)]
    parts = []
    # A script change can occur inside one whitespace-delimited token.
    s = re.sub(r"(?<=[\u0600-\u06ff])(?=[A-Za-z])|(?<=[A-Za-z])(?=[\u0600-\u06ff])", " ", s)
    for tok in s.split(" "):
        lang = "fa" if fa(tok) else "en" if en(tok) else parts[-1][0] if parts else "fa"
        if not parts or lang != parts[-1][0]:
            parts.append((lang, []))
        parts[-1][1].append(tok)
    return [(lang, " ".join(tokens)) for lang, tokens in parts]


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — ByT5 bytes, Repr. 1, primary stress and ezafe
def encode(s):
    return [b + 3 for b in s.encode()] + [1]


def decode(ids):
    return bytes(i - 3 for i in ids if 3 <= i <= 258).decode("utf-8-sig", "replace").strip()


IPA = dict(zip("aAeoiupbtdkgq?fvszSZ;xhCjmnlry",
               "a ɑ e o i u p b t d k ɡ q ʔ f v s z ʃ ʒ ʒ x h tʃ dʒ m n l r j".split(), strict=True))


def persian(repr1):
    words = []
    for word in repr1.split():
        m = re.fullmatch("(.+?)-(ye|e)", word)
        stem, ez = m.groups() if m else (word, "")
        stem = re.sub(r"^\?(?=[aAeoiu])", "", stem.replace("-", ""))
        phones = [IPA[c] for c in stem.replace("zh", "Z") if c in IPA]
        primary = max((i for i, p in enumerate(phones) if p in VOWELS), default=-1)
        units = [(p, int(i == primary)) for i, p in enumerate(phones)]
        units.extend((IPA[c], 2 if IPA[c] in VOWELS else 0) for c in ez)
        if units:
            words.append(units)
    return words


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — English lookup, spelling, suffixes and fallback
ABC = "abcdefghijklmnopqrstuvwxyz"
LETTERS = dict(zip(ABC, ("ˈeɪ|b ˈiː|s ˈiː|d ˈiː|ˈiː|ˈɛ f|dʒ ˈiː|ˈeɪ tʃ|ˈaɪ|dʒ ˈeɪ|k ˈeɪ|ˈɛ l|ˈɛ m|"
                         "ˈɛ n|ˈoʊ|p ˈiː|k j ˈuː|ˈɑːɹ|ˈɛ s|t ˈiː|j ˈuː|v ˈiː|d ˈʌ b əl j uː|ˈɛ k s|w ˈaɪ|z ˈiː").split("|")))
RULES: dict[str, str] = dict(zip("tion ch sh th ph ng ee ea oo ou ow ai ay ck".split(),
                 "ʃ ə n|tʃ|ʃ|θ|f|ŋ|iː|iː|uː|aʊ|aʊ|eɪ|eɪ|k".split("|")))
PATTERN = re.compile("|".join(RULES) + "|.")
RULES.update(zip(ABC, "æ|b|k|d|ɛ|f|ɡ|h|ɪ|dʒ|k|l|m|n|ɑː|p|k|ɹ|s|t|ʌ|v|w|k s|j|z".split("|")))


def lookup(w, lex):
    low = w.lower()
    if low in ("ayem", "peeem"):  # "a.m." and "p.m." as numbers() writes them
        return "ˈeɪ ˈɛ m" if low == "ayem" else "p ˈiː ˈɛ m"
    if lex.get(low):
        return lex[low]
    if (2 <= len(w) <= 4 and w == w.upper() and not re.search("[AEIOU]", w)
            or w in "AI UI UX ID OS TV PC OK FT".split()):
        return " ".join(LETTERS.get(c, "") for c in low)
    for suffix, sound in (("s", " z"), ("ing", " ɪ ŋ"), ("ed", " d")):
        if low.endswith(suffix):
            root = low[:-len(suffix)]
            base = lex.get(root) or (suffix != "s" and lex.get(root + "e"))
            if base:
                return base + sound
    return " ".join(RULES.get(c, "") for c in PATTERN.findall(low))


# Latin letters that do not decompose into A-Z and a mark.
_PLAIN = str.maketrans({"ß": "ss", "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe", "ø": "o", "Ø": "O",
                        "ł": "l", "Ł": "L", "đ": "d", "Đ": "D"})


def english(span, lex):
    # "café" is one word: without this the letter outside A-Z is cut out of it.
    span = "".join(c for c in unicodedata.normalize("NFKD", span.translate(_PLAIN)) if not unicodedata.combining(c))
    words = []
    for word in re.findall("[A-Za-z]+(?:'[A-Za-z]+)?", re.sub("([a-z])([A-Z])", r"\1 \2", span)):
        units = []
        for unit in lookup(word, lex).split():
            level = {"ˈ": 1, "ˌ": 2}.get(unit[0], 0)
            phone = unit[1:] if level else unit
            if phone in PHONES:
                units.append((phone, level))
        if units:
            words.append(units)
    return words


# Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — word boundaries and aligned token/stress tensors
def sequence(parts):
    ids, levels = [1], [0]
    for part in parts:
        if isinstance(part, str):
            if ids[-1] != ID[part]:
                ids.append(ID[part])
                levels.append(0)
            continue
        for word in part:
            if ids[-1] >= 17 or ids[-1] == 4:
                ids.append(3)
                levels.append(0)
            for ph, level in word:
                ids.append(ID[ph] if ph in PHONES else 4)
                levels.append(level if ph in PHONES else 0)
    if max(ids) >= 17:
        return ids + [2], levels + [0]


class _TooLong(Exception):
    """Retry a smaller span instead of accepting a truncated result."""


class Engine:
    # Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — local asset loading
    def __init__(self, root: Path):
        import onnxruntime as ort  # type: ignore[import-not-found]

        cfg = json.loads((root / "tiny-ava-v2.json").read_text("utf8"))
        if (cfg["symbols"], cfg["voices"], cfg["sample_rate"]) != (
                SYMBOLS, ["parisa", "voa_man", "mana", "en_f2"], RATE):
            raise ValueError("Unexpected model metadata")
        with (root / "lexicon_en.tsv").open(encoding="utf8") as f:
            self.lex = {k: v.strip() for k, sep, v in (s.partition("\t") for s in f) if k and sep}
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        ort.disable_telemetry_events()
        self.enc, self.dec, self.tts = (
            ort.InferenceSession(str(root / (file + ".onnx")), options, providers=["CPUExecutionProvider"])
            for file in ("g2p_encoder", "g2p_decoder", "tiny-ava-v2"))

    # Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — full-prefix greedy decoding
    def g2p(self, text: str) -> str:
        import numpy as np  # type: ignore[import-not-found]

        ids = np.array([encode(text)], np.int64)
        mask = np.ones_like(ids)
        hidden, = self.enc.run(["encoder_hidden_states"], {"input_ids": ids, "attention_mask": mask})
        prefix = [0]
        for _ in range(256):
            logits, = self.dec.run(["logits"], {"decoder_input_ids": np.array([prefix], np.int64),
                                                "encoder_hidden_states": hidden, "encoder_attention_mask": mask})
            best = int(np.asarray(logits)[0, -1].argmax())
            if best == 1:
                break
            prefix.append(best)
        else:
            raise _TooLong
        return decode(prefix[1:])

    # Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — sentence frontend
    def phonemize(self, sentence):
        s = compact(sentence)
        if s and s[-1] not in ".!؟?…،,;؛:":
            s += "."
        parts = []
        for punct, value in chunks(normalize(s)):
            if punct:
                parts.append(value)
            else:
                for lang, span in spans(value):
                    words = persian(self.g2p(span)) if lang == "fa" else english(span, self.lex)
                    if not words and any(ch.isalpha() for ch in span):
                        raise ValueError("tiny-ava could not pronounce part of this text.")
                    parts.append(words)
        return sequence(parts)

    # Adapted from tiny-ava (https://github.com/mallahyari/tiny-ava) — inference and peak limiting
    def synthesize(self, sentence: str, voice: Voice, speed: float) -> Any:
        import numpy as np  # type: ignore[import-not-found]

        if len(sentence.encode()) > 255:
            raise _TooLong
        pair = self.phonemize(sentence)
        if not pair:
            raise ValueError("No pronounceable tiny-ava speech in this passage.")
        ids, stress = pair
        if len(ids) >= 512:
            raise _TooLong
        audio, = self.tts.run(["audio"], {
            "tokens": np.array([ids], np.int64), "stress": np.array([stress], np.int64),
            "voice": np.array([voice.sid], np.int64), "speed": np.array([speed], np.float32),
            "pitch_shift": np.array([0.], np.float32), "pitch_range": np.array([1.05], np.float32)})
        audio = np.asarray(audio).ravel()
        if audio.size >= 3000 * 256:  # max_frames * hop
            raise _TooLong
        if not audio.size or not np.isfinite(audio).all() or not audio.any():
            raise ValueError("The tiny-ava model produced invalid audio.")
        peak = float(np.max(np.abs(audio)))
        return audio * (.99 / peak) if peak > .99 else audio


@lru_cache(maxsize=1)
def _load(root: Path) -> Engine:
    if not _verified(root):
        raise RuntimeError("Download the tiny-ava model first.")
    return Engine(root)


@dataclass(frozen=True)
class TinyAvaResult:
    output_path: str
    audio_seconds: float
    elapsed_seconds: float


def generate(text: str, voice_key: str, output_path: str, speed: float = 1.0,
             progress_cb: Callable[[float], None] | None = None,
             cancel_event: threading.Event | None = None) -> TinyAvaResult:
    """Speak one bounded job piece or a preview, retrying any capped span."""
    import numpy as np  # type: ignore[import-not-found]

    from . import tts_job

    _check_cancel(cancel_event)
    if not .7 <= speed <= 1.4:
        raise ValueError("tiny-ava speed must be between 0.7 and 1.4.")
    pieces = tts_job.split_for_engine("tinyava", text, voice_key)
    if len(pieces) != 1 or not tts_job.has_speech(text):
        raise ValueError("Expected one pronounceable tiny-ava piece.")
    engine = _load(model_dir())
    voice = voice_by_key(voice_key)
    start = time.monotonic()
    waves = []

    def speak(part: str) -> None:
        _check_cancel(cancel_event)
        if not tts_job.has_speech(part):
            return
        try:
            audio = engine.synthesize(part.strip(), voice, speed)
        except _TooLong:
            if len(part.strip()) <= 1:
                raise ValueError("tiny-ava could not finish this passage.") from None
            for smaller in tts_job.split_text(part, len(part.strip()) // 2):
                speak(smaller)
            return
        if waves:
            waves.append(np.zeros(RATE // 10, np.float32))
        waves.append(audio)

    speak(pieces[0])
    _check_cancel(cancel_event)
    samples = np.concatenate(waves)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(output_path, "wb") as out:
        out.setparams((1, 2, RATE, 0, "NONE", ""))
        out.writeframes(np.rint(samples * 32767).astype("<i2").tobytes())
    synthetic_audio.tag_wav(output_path)
    if progress_cb:
        progress_cb(1.)
    return TinyAvaResult(output_path, samples.size / RATE, time.monotonic() - start)
