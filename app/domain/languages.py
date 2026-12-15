"""Language tables shared across the UI and download services."""
from __future__ import annotations

import re
from collections.abc import Iterable

from app import rtl_shaping
from app.i18n import N_, _, ngettext, pgettext, translate
from core.language_prior import normalize_whisper_language

# Display name → comma-separated yt-dlp subtitle language codes.
# The names are English and stable: they are the stored value of the Download
# tab's Subtitles choice (config ``download_subtitle_lang``) and are looked up
# by name, so they are never translated in place. ``N_`` only marks them for the
# catalog; show one with :func:`subtitle_language_label`.
# Order: Automatic, English, then alphabetical by display name. Multi-variant
# entries collapse the codes YouTube actually uses (e.g. zh-Hans + zh-CN).
SUBTITLE_LANGUAGES: list[tuple[str, str]] = [
    (N_("Automatic"), ""),
    (N_("English"), "en"),
    (N_("Afrikaans"), "af"),
    (N_("Albanian"), "sq"),
    (N_("Amharic"), "am"),
    (N_("Arabic"), "ar"),
    (N_("Armenian"), "hy"),
    (N_("Azerbaijani"), "az"),
    (N_("Basque"), "eu"),
    (N_("Belarusian"), "be"),
    (N_("Bengali"), "bn"),
    (N_("Bosnian"), "bs"),
    (N_("Bulgarian"), "bg"),
    (N_("Catalan"), "ca"),
    (N_("Cebuano"), "ceb"),
    (N_("Chinese (Simplified)"), "zh-Hans,zh-CN"),
    (N_("Chinese (Traditional)"), "zh-Hant,zh-TW"),
    (N_("Corsican"), "co"),
    (N_("Croatian"), "hr"),
    (N_("Czech"), "cs"),
    (N_("Danish"), "da"),
    (N_("Dutch"), "nl"),
    (N_("Esperanto"), "eo"),
    (N_("Estonian"), "et"),
    (N_("Finnish"), "fi"),
    (N_("French"), "fr"),
    (N_("Frisian"), "fy"),
    (N_("Galician"), "gl"),
    (N_("Georgian"), "ka"),
    (N_("German"), "de"),
    (N_("Greek"), "el"),
    (N_("Gujarati"), "gu"),
    (N_("Haitian Creole"), "ht"),
    (N_("Hausa"), "ha"),
    (N_("Hawaiian"), "haw"),
    (N_("Hebrew"), "iw"),
    (N_("Hindi"), "hi"),
    (N_("Hmong"), "hmn"),
    (N_("Hungarian"), "hu"),
    (N_("Icelandic"), "is"),
    (N_("Igbo"), "ig"),
    (N_("Indonesian"), "id"),
    (N_("Irish"), "ga"),
    (N_("Italian"), "it"),
    (N_("Japanese"), "ja"),
    (N_("Javanese"), "jv"),
    (N_("Kannada"), "kn"),
    (N_("Kazakh"), "kk"),
    (N_("Khmer"), "km"),
    (N_("Korean"), "ko"),
    (N_("Kurdish"), "ku"),
    (N_("Kyrgyz"), "ky"),
    (N_("Lao"), "lo"),
    (N_("Latin"), "la"),
    (N_("Latvian"), "lv"),
    (N_("Lithuanian"), "lt"),
    (N_("Luxembourgish"), "lb"),
    (N_("Macedonian"), "mk"),
    (N_("Malagasy"), "mg"),
    (N_("Malay"), "ms"),
    (N_("Malayalam"), "ml"),
    (N_("Maltese"), "mt"),
    (N_("Maori"), "mi"),
    (N_("Marathi"), "mr"),
    (N_("Mongolian"), "mn"),
    (N_("Myanmar (Burmese)"), "my"),
    (N_("Nepali"), "ne"),
    (N_("Norwegian"), "no"),
    (N_("Nyanja (Chichewa)"), "ny"),
    (N_("Pashto"), "ps"),
    (N_("Persian"), "fa"),
    (N_("Polish"), "pl"),
    (N_("Portuguese (Portugal, Brazil)"), "pt"),
    (N_("Punjabi"), "pa"),
    (N_("Romanian"), "ro"),
    (N_("Russian"), "ru"),
    (N_("Samoan"), "sm"),
    (N_("Scots Gaelic"), "gd"),
    (N_("Serbian"), "sr"),
    (N_("Sesotho"), "st"),
    (N_("Shona"), "sn"),
    (N_("Sindhi"), "sd"),
    (N_("Sinhala (Sinhalese)"), "si"),
    (N_("Slovak"), "sk"),
    (N_("Slovenian"), "sl"),
    (N_("Somali"), "so"),
    (N_("Spanish"), "es"),
    (N_("Sundanese"), "su"),
    (N_("Swahili"), "sw"),
    (N_("Swedish"), "sv"),
    (N_("Tagalog (Filipino)"), "tl"),
    (N_("Tajik"), "tg"),
    (N_("Tamil"), "ta"),
    (N_("Telugu"), "te"),
    (N_("Thai"), "th"),
    (N_("Turkish"), "tr"),
    (N_("Ukrainian"), "uk"),
    (N_("Urdu"), "ur"),
    (N_("Uzbek"), "uz"),
    (N_("Vietnamese"), "vi"),
    (N_("Welsh"), "cy"),
    (N_("Xhosa"), "xh"),
    (N_("Yiddish"), "yi"),
    (N_("Yoruba"), "yo"),
    (N_("Zulu"), "zu"),
]

# Caption downloads accept languages that Whisper would silently treat as Auto.
WHISPER_LANGUAGES = {
    name: code for name, tags in SUBTITLE_LANGUAGES
    if (code := normalize_whisper_language(tags))
}


def transcribe_language_names(backend: object) -> list[str]:
    """Spoken choices for the file picker, keeping other engines' existing options."""
    from core.backends.availability import normalise_engine

    if normalise_engine(backend) in ("faster_whisper", "mlx_whisper", "whisper_cpp"):
        return list(WHISPER_LANGUAGES)
    return [name for name, tags in SUBTITLE_LANGUAGES if tags]


# yt-dlp interprets every ``--sub-langs`` entry as a regular expression (its
# own docs example is ``--sub-langs "en.*,ja"``), which is why this app used
# to ship ``en.*`` and download seven translated caption files instead of one
# (see docs/auto-subtitles-feature.md). The table above only ever wants an
# EXACT code, so any regex metacharacter is escaped before the value reaches
# yt-dlp. This matters because the code can come from video metadata:
# ``app.services.format_service`` copies yt-dlp's ``language`` field straight
# out of the site's JSON, so a crafted/odd value like ``.*`` would match every
# caption track while a malformed one like ``en(`` is not a valid pattern at
# all. Hyphen is deliberately NOT escaped — it is a literal outside a
# character class, and every real code (``zh-Hans``, ``pt-BR``) must pass
# through unchanged.
_SUB_LANG_REGEX_METACHARS = re.compile(r"([.^$*+?{}\[\]\\|()])")


def subtitle_lang_args(lang: str) -> str:
    """Convert a comma-separated lang spec to the form yt-dlp's ``--sub-langs`` accepts.

    Trims whitespace, drops empty entries, and escapes regex metacharacters
    so yt-dlp matches each code literally instead of treating it as a
    pattern. Returns the empty string if nothing is left.
    """
    codes = [c.strip() for c in (lang or "").split(",") if c.strip()]
    return ",".join(_SUB_LANG_REGEX_METACHARS.sub(r"\\\1", c) for c in codes)


# A bare language code ("pt", "en", "es") also stands for its regional tracks:
# sites label captions "pt-BR", "en-GB" or "es-419", and yt-dlp full-matches
# each --sub-langs entry, so a bare "pt" fetched nothing for a video whose only
# track is "pt-BR". Only a region suffix (two letters or a three-digit UN M49
# area) is added: "en-orig" and script variants such as "zh-Hans" stay out.
# The region must be UPPER case even though yt-dlp matches case-blind (the
# scoped (?-i:...) flag): YouTube names its machine translations of an
# uploader track "<target>-<source>" in lower case ("en-ja", "pt-en"), and
# those must not be pulled in (one per uploader track).
_BARE_LANG_RE = re.compile(r"[a-z]{2,3}")
_REGION_SUFFIX = r"(?:-(?-i:[A-Z]{2})|-[0-9]{3})?"


def _lang_pattern(code: str) -> str:
    if _BARE_LANG_RE.fullmatch(code):
        return code + _REGION_SUFFIX
    return _SUB_LANG_REGEX_METACHARS.sub(r"\\\1", code)


def subtitle_lang_patterns(lang: str) -> str:
    """The ``--sub-langs`` value for a comma-separated lang spec.

    Like :func:`subtitle_lang_args` (every code literal, metacharacters
    escaped), except that a bare code also matches its regional variants:
    ``"pt"`` -> ``pt(?:-(?-i:[A-Z]{2})|-[0-9]{3})?`` covers pt-BR and pt-PT
    but not the translation key ``pt-en``.
    """
    codes = [c.strip() for c in (lang or "").split(",") if c.strip()]
    return ",".join(_lang_pattern(c) for c in codes)


def lang_code_matches(wanted: str, code: str) -> bool:
    """True when caption track *code* is what ``--sub-langs`` gets for *wanted*
    (same rule as :func:`subtitle_lang_patterns`; yt-dlp matches case-blind)."""
    wanted = (wanted or "").strip()
    if not wanted:
        return False
    return re.fullmatch(_lang_pattern(wanted), code or "", re.IGNORECASE) is not None


# The short names ``caption_language_name`` returns for the entries with a
# qualifier in brackets ("Chinese (Simplified)" -> "Chinese").
_SHORT_NAMES = (
    N_("Chinese"), N_("Myanmar"), N_("Nyanja"), N_("Portuguese"), N_("Sinhala"), N_("Tagalog"),
)
_KNOWN_NAMES = frozenset([name for name, _codes in SUBTITLE_LANGUAGES] + list(_SHORT_NAMES))


def subtitle_language_label(name: str) -> str:
    """``name`` as shown to the user: a name of ``SUBTITLE_LANGUAGES`` (or its short form)
    in the interface language; anything else (a bare caption code) unchanged."""
    return translate(name) if name in _KNOWN_NAMES else name


CAPTION_BAR_MAX_LANGUAGES = 6
_AUTO_ORIGINAL_SUFFIX = "-orig"


def caption_language_name(code: str) -> str:
    """Display name for a yt-dlp caption code: ``"es"`` -> ``"Spanish"``, else the code."""
    base = code[: -len(_AUTO_ORIGINAL_SUFFIX)] if code.endswith(_AUTO_ORIGINAL_SUFFIX) else code
    for name, codes in SUBTITLE_LANGUAGES:
        entries = [c.strip() for c in codes.split(",") if c.strip()]
        if base in entries:
            return name.split(" (")[0]
    head = base.split("-")[0]
    if head != base:
        for name, codes in SUBTITLE_LANGUAGES:
            if head in [c.strip() for c in codes.split(",")]:
                return name.split(" (")[0]
    return base


def real_caption_langs(caption_langs: dict[str, str]) -> dict[str, str]:
    """Drop YouTube's automatic translations when the real speech-recognition track exists.

    YouTube lists an automatic translation into every language beside the one real
    track (``xx-orig``, with ``xx`` itself as its alias). When that track is present
    only it and its alias are kept, so "available" never means "machine-translated".
    """
    originals = {c for c, kind in caption_langs.items() if kind == "auto" and c.endswith(_AUTO_ORIGINAL_SUFFIX)}
    if not originals:
        return caption_langs
    keep = originals | {c[: -len(_AUTO_ORIGINAL_SUFFIX)] for c in originals}
    return {c: kind for c, kind in caption_langs.items() if kind != "auto" or c in keep}


def caption_availability_text(
    caption_langs: dict[str, str], prefer: Iterable[str] = (),
) -> str:
    """One line naming the languages that already have subtitles, or ``""`` for none.

    *caption_langs* is the ``code -> "manual" / "auto"`` map of the format lookup.
    Subtitles made by the uploader come first, automatic ones after. YouTube lists
    an automatic translation into every language next to the one real speech
    recognition track (``xx-orig``); when such a track exists only it is shown, so
    the line never claims a hundred languages. At most ``CAPTION_BAR_MAX_LANGUAGES``
    are named, the rest are counted. Languages in *prefer* (the chosen subtitle
    language, the video's own) are named first, so a video with forty uploader
    subtitle tracks does not open with whichever sorts first.
    """
    if not caption_langs:
        return ""
    caption_langs = real_caption_langs(caption_langs)
    manual = [c for c, kind in caption_langs.items() if kind == "manual"]
    automatic = [c for c, kind in caption_langs.items() if kind == "auto"]
    entries: list[tuple[str, bool]] = []  # (English name, made by the uploader)
    seen: set[str] = set()
    for codes, by_uploader in ((manual, True), (automatic, False)):
        for code in codes:
            name = caption_language_name(code)
            if name not in seen:
                seen.add(name)
                entries.append((name, by_uploader))
    if not entries:
        return ""
    wanted = [caption_language_name(code) for code in prefer if code]
    entries.sort(key=lambda e: wanted.index(e[0]) if e[0] in wanted else len(wanted))
    shown = entries[:CAPTION_BAR_MAX_LANGUAGES]
    # rtl_shaping.join, not str.join: the parts are shaped on Linux and the whole is shaped again
    # inside the next _(); the plain result everywhere else.
    text = rtl_shaping.join(pgettext("list separator", ", "), (
        _("{language} (made by the uploader)", language=subtitle_language_label(name))
        if by_uploader else _("{language} (automatic)", language=subtitle_language_label(name))
        for name, by_uploader in shown
    ))
    extra = len(entries) - len(shown)
    if extra > 0:
        text = ngettext("{languages} and {n} more", "{languages} and {n} more", extra,
                        languages=text)
    return _("Subtitles available: {languages}", languages=text)


def automatic_caption_code(caption_langs: dict[str, str], detected: str) -> str:
    """Use the original track's exact key when no ordinary speech-language track exists."""
    code = (detected or "").strip()
    original = code + _AUTO_ORIGINAL_SUFFIX
    if code and caption_langs.get(original) == "auto":
        if not any(lang_code_matches(code, key) for key in real_caption_langs(caption_langs)):
            return original
    return code


def resolve_caption_kind(
    caption_langs: dict[str, str], lang_codes_csv: str, fallback_lang: str = "",
) -> str:
    """"manual", "auto", or "" for whichever candidate code first matches.

    *caption_langs* maps a caption language code to ``"manual"`` or
    ``"auto"`` (see ``app.services.format_service.caption_lang_map``).
    *lang_codes_csv* is a ``SUBTITLE_LANGUAGES``-style comma list (one
    entry can cover several codes, e.g. ``"zh-Hans,zh-CN"``); an empty
    string means "Automatic", so *fallback_lang* -- the format lookup's
    best-effort detected language -- is tried instead. This mirrors how
    the existing subtitle-download feature resolves "Automatic"
    (``DownloadService.resolve_subtitle_lang``), so the "use captions instead" shortcut
    always agrees with what the checkbox+combo would have fetched.
    """
    if not caption_langs:
        return ""
    caption_langs = real_caption_langs(caption_langs)
    candidates = [c.strip() for c in (lang_codes_csv or "").split(",") if c.strip()]
    if not candidates and fallback_lang:
        candidates = [automatic_caption_code(caption_langs, fallback_lang)]
    for code in candidates:
        kind = caption_langs.get(code, "")
        if kind:
            return kind
        # A regional track ("pt-BR" for "pt"), which the download fetches too.
        # Uploader tracks first, as yt-dlp prefers them over automatic ones.
        variants = [k for c, k in caption_langs.items() if lang_code_matches(code, c)]
        if variants:
            return "manual" if "manual" in variants else variants[0]
    return ""
