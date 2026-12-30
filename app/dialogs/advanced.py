"""Modal Advanced settings dialog.

Everyday settings come first and are open: the app itself, output formats, the
model, noise, the watched folder. Everything else is closed: "More options"
inside a section, or a whole expert section (prompt and hotwords, AI tools,
video downloads). The search box finds a setting by its label or its help
text and opens the place it is in. A per-engine setup section, and the LLM
provider's own fields, only appear while that engine/provider is picked.
"""
from __future__ import annotations

import copy
import logging
import os
import re
import sys
import threading
import tkinter as tk
import unicodedata
import weakref
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk
from typing import TYPE_CHECKING, Any, cast

from core.backends.availability import (
    ENGINE_CHOICES,
    EngineStatus,
    engine_options,
    engine_status,
    engine_value_for_label,
    format_engine_status,
)
from core import distribution, offline, storage, subtitle_edit, tts_plan
from core.config import (
    DEFAULT_CONFIG,
    LoadedConfig,
    gpu_temperature_ceiling,
    read_number,
    NOISY_AUDIO_PRESET,
    save_config,
    sync_from_disk,
    webhook_secret_from_input,
)
from core.corrections import parse as parse_corrections
from core.paths import typed_folder
from core.language_models import (
    KIRINKI_LABEL, KIRINKI_LANGUAGE_KEY, KIRINKI_MODELS, KIRINKI_RATES, TINY_LANGUAGE_KEY, kirinki_row, tiny_row,
)
from core.stats import forget_install_id
from core.model_manager import (
    DEFAULT_MODEL_SLUG,
    catalog_entry_info,
    catalog_models,
    catalog_resolve_entry,
    model_downloaded,
)
from core.writers import supported_formats

from app.domain.cookies import (
    cookie_browser_choices,
    cookie_browser_label,
    cookie_browser_value,
)
from app import i18n, rtl_layout
from app.domain.log_line import for_details, for_person
from app.dpi import centred_position, place_over, px, scaled, scaled_size, text_px, work_area
from app.widgets.grab import take_grab_over
from app.i18n import N_, _, ngettext, pgettext, plain, rtl_marks, translate
from app.model_text import localize_model_label
from app.offline_text import refusal_text, shown_error
from app.theme import bidi_display, fonts, script_fonts, tokens
from app.widgets import tray
from app.widgets.disclosure import Disclosure, make_link
from app.widgets.notice import dock_notices, notify
from app.widgets.platform import folder_label, pack_dialog_buttons
from app.widgets.wheel import WheelSteps, bind_wheel_while_inside
from app.widgets.tooltip import (
    bind_tooltip,
    collapsible_section,
    help_icon,
    section_labelframe,
)

logger = logging.getLogger(__name__)

_model_jobs: weakref.WeakSet[threading.Thread] = weakref.WeakSet()


def _start_model_job(worker: Callable[[], None], name: str) -> None:
    """A download can outlive the settings dialog that started it."""
    from core._threads import safe_thread

    job = safe_thread(worker, name=name)
    if job is not None:
        _model_jobs.add(job)


def tinyasr_offer(*, kirinki: bool = False) -> str:
    """The sentence above :func:`tinyasr_source`, whose first line completes it."""
    if kirinki:
        return _("Error rate in clearly read speech:")
    return _("Small and fast. Errors in clearly read speech:")


def tinyasr_source(language: str) -> str:
    """Rates, then name, author, licence, size and address: names and numbers, the same in every language.
    The rates have their own line because they changed places inside a right-to-left sentence."""
    from core.backends.tinyasr import size_mb
    from core.language_models import TINY_LANGUAGES, TINY_MODELS

    rates, row = TINY_LANGUAGES[language], TINY_MODELS[language]
    turbo = "–" if rates.whisper is None else f"{rates.whisper:.0f}%"
    return (f"TinyASR {rates.errors:.0f}% · Whisper Turbo {turbo}\n"
            f"TinyASR · Telegram · Dmytro Karaush · {row.licence} · {size_mb(language)} MB\n{row.source}")


def kirinki_source(language: str) -> str:
    """Error rates on the same FLEURS sample as the lighter model."""
    from core.language_models import TINY_LANGUAGES

    row = KIRINKI_MODELS[language]
    rate = TINY_LANGUAGES[language].whisper
    turbo = "–" if rate is None else f"{rate:.0f}%"
    return (f"Kirinki {KIRINKI_RATES[language]:.1f}% · Whisper Turbo {turbo} · FLEURS\n"
            f"{KIRINKI_LABEL} · {row.licence} · 133 MB\n{row.source}")


def tinyasr_labels() -> dict[str, str]:
    """The languages TinyASR is offered for, with their names in the interface language, sorted by name."""
    from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label
    from core.language_models import tiny_language

    names = {code: subtitle_language_label(name) for name, tag in SUBTITLE_LANGUAGES
             if tag and (code := tiny_language(tag))}
    return dict(sorted(names.items(), key=lambda item: item[1].casefold()))


def tinyasr_files(app: "App", language: str, refresh: Callable[[], None], *, remove: bool = False,
                  kirinki: bool = False) -> None:
    from core.backends import kirinki_be, tinyasr

    files = kirinki_be if kirinki else tinyasr
    name = KIRINKI_LABEL if kirinki else "TinyASR"

    def work() -> None:
        try:
            if remove:
                files.remove(language)
            else:
                files.install(language)
                app.log_threadsafe(_("Downloaded: {name}", name=name + " · " + tinyasr_labels()[language]))
        except Exception as exc:
            if str(exc) == files._BUSY or offline.is_refusal(exc):
                message = shown_error(exc)
            elif remove:
                message = _("Remove") + " · " + name + " · " + _("Failed.")
            else:
                message = _("Could not download the model") + " · " + name
            app.log_threadsafe(for_person(message, detail=str(exc), problem=True))
            return
        app.post_to_main(refresh)

    if not remove:
        app.log(_("Downloading…"))
    _start_model_job(work, "kirinki-files" if kirinki else "tinyasr-files")


if TYPE_CHECKING:
    from app.app import App


# Output-format checkbox labels. Defaults to NAME.upper(); override
# here when the registry key isn't a clean display string. ``smtv_docx``
# is the transcription team's templated Word export.
_FORMAT_LABELS: dict[str, str] = {
    "smtv_docx": "SMTV transcription",
    # Bare "ASS" is opaque, and the acronym reads badly on its own.
    "ass": N_("ASS (styled subtitles / karaoke)"),
    "docx": N_("Word (DOCX)"),
    # Without an override these fall back to name.upper(): "EXPRESS_SCRIBE"
    # renders with a literal underscore (looks like a raw identifier, not a
    # label) and "INQSCRIBE" loses the product's own InqScribe capitalisation.
    "express_scribe": "Express Scribe",
    "inqscribe": "InqScribe",
}
# The formats most people want, in the order the ticks show them; the others are
# behind "More options".
_EVERYDAY_FORMATS = ("txt", "docx", "pdf", "srt", "vtt", "json")
# Shown as they are in every language: product names, and the video-site
# team's export (that feature stays English-only).
_UNTRANSLATED_FORMAT_LABELS = frozenset({"smtv_docx", "express_scribe", "inqscribe"})

# One-line "what is this / who uses it" for each output format's hover-help
# icon. Most of these acronyms (ELAN, InqScribe, Express Scribe, LRC, TSV)
# mean nothing to a non-technical user staring at a grid of checkboxes with
# no other explanation — added in the 2026-08-14 readability pass. Every
# key from core.writers.supported_formats() must appear here.
_FORMAT_HELP: dict[str, str] = {
    "srt": N_("The most common subtitle format. Works in VLC, YouTube "
           "uploads, and nearly every video player/editor."),
    "ass": N_("Styled subtitles with per-word karaoke highlighting and text "
           "effects. Used by subtitle editors like Aegisub."),
    "vtt": N_("The web-standard subtitle format (HTML5 video, YouTube). "
           "Also supports per-word karaoke highlighting."),
    "tsv": N_("Tab-separated start and end times in milliseconds, with text. "
           "For Audacity labels, remove the header and divide both times by 1,000."),
    "txt": N_("Plain text, one line per segment, no timestamps — for "
           "reading or pasting the transcript elsewhere."),
    "json": N_("This app's own detailed format: every timestamp, word and "
            "speaker label. What Convert / re-import and the transcript "
            "viewer read."),
    "lrc": N_("Synced-lyrics format used by music players and some karaoke "
           "tools."),
    "md": N_("Markdown with bold timestamps — readable on GitHub, Notion, "
          "or any Markdown viewer."),
    "otr": N_("Round-trips with the free otranscribe.com web transcript "
           "editor."),
    "elan": N_("For ELAN, a linguistics annotation tool used in language "
            "research and documentation."),
    "inqscribe": N_("For InqScribe, a transcription-editing application."),
    "express_scribe": N_("For Express Scribe, transcription software often "
                       "paired with a foot pedal. Export-only."),
    "docx": N_("A Microsoft Word document with the transcript text."),
    "pdf": N_("A PDF of the transcript, ready to print or share."),
    "smtv_docx": "Fills the Supreme Master TV transcription team's exact "
                 "Word template layout.",
}


_SPONSORBLOCK_CATEGORIES = [
    ("sponsor", N_("Sponsor")),
    ("intro", N_("Intro")),
    ("outro", N_("Outro")),
    ("interaction", N_("Interaction reminder")),
    ("selfpromo", N_("Self-promo")),
    ("preview", N_("Preview/recap")),
    ("filler", N_("Filler tangent")),
]


# Engine picker — the SAME registry the Transcribe tab's Engine dropdown
# reads (core.backends.availability), so the two pickers can't drift apart.
_BACKEND_CHOICES: list[tuple[str, str]] = ENGINE_CHOICES
# Still read externally (tests/core/test_nvidia_asr.py) even though this
# module's own parse sites all migrated to engine_value_for_label, which
# additionally strips the "⚠" marker those plain labels don't
# carry -- keep both.
_BACKEND_LABEL_TO_VALUE = {label: value for label, value in _BACKEND_CHOICES}
_BACKEND_VALUE_TO_LABEL = {value: label for label, value in _BACKEND_CHOICES}

# "Jump to" sidebar: a link label -> the small grey caption placed above it,
# starting a new group of links (the closed expert sections).
_NAV_GROUP_CAPTIONS: dict[str, str] = {"Names and unusual words": N_("More options")}

# LLM provider picker — which implementation "Enable local LLM" turns on.
_LLM_PROVIDER_CHOICES: list[tuple[str, str]] = [
    (N_("Local — offline, downloaded model"), "local"),
    (N_("Remote — your own OpenAI-compatible API"), "remote"),
]
_LLM_PROVIDER_LABEL_TO_VALUE = {label: value for label, value in _LLM_PROVIDER_CHOICES}
_LLM_PROVIDER_VALUE_TO_LABEL = {value: label for label, value in _LLM_PROVIDER_CHOICES}

# Step-by-step help for getting a Google Cloud service-account JSON. Each
# entry is (numbered text, optional clickable URL). The URLs open the exact
# console pages; screenshots are not embedded.
_GCLOUD_HELP_STEPS: list[tuple[str, str]] = [
    (
        N_("1. Create or pick a Google Cloud project."),
        "https://console.cloud.google.com/projectcreate",
    ),
    (
        N_("2. Enable the Speech-to-Text API for that project."),
        "https://console.cloud.google.com/apis/library/speech.googleapis.com",
    ),
    (
        N_("3. (Optional but recommended) Make sure billing is on to unlock "
        "the 60 free min/month + $300 credit."),
        "https://console.cloud.google.com/billing",
    ),
    (
        N_("4. Create a service account, then give it the role "
        "'Cloud Speech-to-Text User' (for Batch mode also "
        "'Storage Object Admin' on your bucket)."),
        "https://console.cloud.google.com/iam-admin/serviceaccounts",
    ),
    (
        N_("5. On that service account: Keys > Add key > Create new key > "
        "JSON > Download. Keep this file private."),
        "",
    ),
    (
        N_("6. Back here, click 'Browse...' and pick that downloaded .json "
        "file. Then click 'Test connection'."),
        "",
    ),
]
_GCLOUD_OFFICIAL_GUIDE = (
    "https://cloud.google.com/speech-to-text/docs/before-you-begin"
)
_GCLOUD_USAGE_CONSOLE = "https://console.cloud.google.com/billing"

# The engines that run the model picked in "Whisper model".
_WHISPER_CATALOG_ENGINES = ("faster_whisper", "mlx_whisper")

# Denoise strength: the values config.json stores, in picker order.
_DENOISE_LEVELS: tuple[str, ...] = ("auto", "light", "medium", "strong")


def _format_label(name: str) -> str:
    """Checkbox label of output format ``name`` in the interface language."""
    if not distribution.filter_output_formats([name]):
        return ""
    label = _FORMAT_LABELS.get(name, name.upper())
    if name in _UNTRANSLATED_FORMAT_LABELS or name not in _FORMAT_LABELS:
        return label  # a product name, the English-only export, or a format id
    return translate(label)


def _format_help(name: str) -> str:
    """Hover help of output format ``name`` in the interface language."""
    if not distribution.filter_output_formats([name]):
        return ""
    text = _FORMAT_HELP.get(name, "")
    if not text or name == "smtv_docx":
        return text  # the video-site team's export stays English-only
    return translate(text)


def _denoise_level_labels() -> dict[str, str]:
    """Stored denoise value -> the label the strength picker shows."""
    return {
        "auto": pgettext("denoise strength", "auto"),
        "light": pgettext("denoise strength", "light"),
        "medium": pgettext("denoise strength", "medium"),
        "strong": pgettext("denoise strength", "strong"),
    }


def _denoise_level_value(label: str) -> str:
    """The stored value for a strength-picker label (an unknown label is kept as it is)."""
    for value, shown in _denoise_level_labels().items():
        if label in (shown, value):
            return value
    return label


def _llm_provider_labels() -> list[str]:
    """The LLM provider picker's labels, in the interface language."""
    return [translate(label) for label, _value in _LLM_PROVIDER_CHOICES]


def _llm_provider_label(value: str) -> str:
    """The picker label for stored ``llm_provider`` value (the first choice if unknown)."""
    english = _LLM_PROVIDER_VALUE_TO_LABEL.get(value, _LLM_PROVIDER_CHOICES[0][0])
    return translate(english)


def _llm_provider_value(label: str) -> str:
    """The stored ``llm_provider`` value for a picker label (translated or English)."""
    for english, value in _LLM_PROVIDER_CHOICES:
        if label in (english, translate(english)):
            return value
    return "local"


def _model_choice_label(base: str, downloaded: bool) -> str:
    """A Whisper-model picker label: the catalog label plus its on-disk status."""
    if sys.platform == "win32" and rtl_marks():
        # Keep both brackets in one run even when Tk splits a long model name.
        status = (_("[OK - downloaded]   {model}", model="") if downloaded
                  else _("[needs download]   {model}", model=""))
        # The displayed strings also key the picker. Preserve custom names verbatim.
        return status.rstrip() + "   " + base
    if sys.platform == "darwin":  # Aqua clips the end of long entries.
        if downloaded:
            return _("[OK - downloaded]   {model}", model=base)
        return _("[needs download]   {model}", model=base)
    if downloaded:
        return _("{model}   [OK - downloaded]", model=base)
    return _("{model}   [needs download]", model=base)


# --- interface-language picker ("App behaviour") ---------------------------------------------

#: The stored ``ui_language`` value of the picker's first entry.
_UI_LANGUAGE_AUTO = "auto"
# After "Automatic", the languages come in groups by the script of their own name (Latin first),
# each group sorted alphabetically: a person finds their own language at a glance among 42.
# Prefixes of the Unicode character names.
_SCRIPT_GROUPS: tuple[tuple[str, ...], ...] = (
    ("LATIN",),
    ("CYRILLIC",),
    ("GREEK",),
    ("ARABIC", "HEBREW"),
    ("DEVANAGARI", "BENGALI"),
    ("THAI",),
    ("CJK", "HIRAGANA", "KATAKANA", "HANGUL"),
)
# Windows: a font with glyphs for the scripts that neither Segoe UI nor app.theme.script_fonts
# covers (Nirmala UI, Leelawadee UI and Malgun Gothic ship with Windows 8.1, 10 and 11).
_ENDONYM_FAMILIES_WINDOWS = {
    "DEVANAGARI": "Nirmala UI",
    "BENGALI": "Nirmala UI",
    "THAI": "Leelawadee UI",
    "HANGUL": "Malgun Gothic",
}


def _first_letter_script(text: str) -> str:
    """The first word of the Unicode name of ``text``'s first letter ("LATIN", "THAI", ...)."""
    for ch in text:
        if ch.isalpha():
            return unicodedata.name(ch, "").split(" ")[0]
    return ""


def _script_group(endonym: str) -> int:
    """The picker group of a language's own name (``_SCRIPT_GROUPS`` index; unknown scripts last)."""
    script = _first_letter_script(endonym)
    for index, prefixes in enumerate(_SCRIPT_GROUPS):
        if script in prefixes:
            return index
    return len(_SCRIPT_GROUPS)


def _sort_text(text: str) -> str:
    """``text`` for sorting: case folded, accents ignored ("Čeština" sorts as "cestina")."""
    decomposed = unicodedata.normalize("NFKD", text)
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    # Composed again: a Hangul syllable decomposes into its letters, which sort before Han.
    return unicodedata.normalize("NFC", bare).casefold()


# Scripts whose words are found anywhere in a text: written without spaces between words (Han,
# kana, Thai, Lao, Myanmar, Khmer), or with prefixes and compounds in one word (Hebrew, Arabic, Hangul).
_JOINED_SCRIPTS = ("\u0590-\u07bf\u08a0-\u08ff\u0e00-\u0eff\u1000-\u109f\u1100-\u11ff\u1780-\u17ff"
                   "\u3040-\u30ff\u3130-\u318f\u3400-\u9fff\uac00-\ud7af")
_JOINED_RE = re.compile(f"[{_JOINED_SCRIPTS}]")
_INSIDE_WORD_RE = re.compile(f"[^\\W_{_JOINED_SCRIPTS}]")


def _word_in(word: str, text: str) -> bool:
    """True when a word of ``text`` starts with ``word``; both from :func:`_sort_text`."""
    if _JOINED_RE.match(word) or not word[0].isalnum():
        return word in text
    return any(not start or not _INSIDE_WORD_RE.match(text[start - 1])
               for start in (m.start() for m in re.finditer(re.escape(word), text)))


def _ui_language_label(lang: i18n.LanguageInfo) -> str:
    """A picker entry: the language's own name, nothing else."""
    # macOS draws a line that starts with a right-to-left name right to left; Windows and Linux
    # keep left to right.
    return bidi_display.ltr_base(lang.endonym)


def _ui_language_choices(current: object = _UI_LANGUAGE_AUTO) -> list[tuple[str, str]]:
    """(label, stored ``ui_language`` value) of every picker entry, in picker order.

    "Automatic (system language)" first, then ``i18n.available_languages()`` by their own names.
    A ``current`` setting the list does not offer (a language whose catalog is gone or not
    offered yet, the pseudo-locale) is added at the end as it is, so the dialog shows the truth
    and Save keeps it.
    """
    languages = sorted(
        i18n.available_languages(),
        key=lambda lang: (_script_group(lang.endonym), _sort_text(lang.endonym), lang.code),
    )
    choices = [(_("Automatic (system language)"), _UI_LANGUAGE_AUTO)]
    choices += [(_ui_language_label(lang), lang.code) for lang in languages]
    if _ui_language_index(choices, current) is None:
        value = str(current).strip()
        known = i18n.LANGUAGES_BY_CODE.get(value)
        choices.append((bidi_display.ltr_base(known.endonym) if known else value, value))
    return choices


def _ui_language_index(choices: list[tuple[str, str]], value: object) -> int | None:
    """The index of the entry that stands for setting ``value`` ("" and None mean "auto")."""
    def norm(setting: object) -> str:
        text = "" if setting is None else str(setting).strip()
        return (text or _UI_LANGUAGE_AUTO).replace("_", "-").lower()

    wanted = norm(value)
    for index, (_label, stored) in enumerate(choices):
        if norm(stored) == wanted:
            return index
    return None


def _ui_language_family(code: str, text: str, installed: Collection[str]) -> str | None:
    """Windows: an installed font family with glyphs for ``text``, the name of language ``code``.

    Tk on Windows borrows a missing glyph from another font, character by character, and under
    the theme's font on Windows 10 (a family that is missing there) Chinese and Japanese names
    get a mix of fonts. The Han names get the font of their own region from
    ``app.theme.script_fonts``, Devanagari, Bengali, Thai and Korean a font that has the script,
    everything else Segoe UI. None elsewhere: macOS and Linux pick a font per script themselves.
    """
    if not sys.platform.startswith("win"):
        return None
    key = script_fonts.font_key(text, code)
    family = tokens.FONT_FAMILIES_WINDOWS.get(key) if key else None
    if family is None:
        family = _ENDONYM_FAMILIES_WINDOWS.get(_first_letter_script(text))
    if family is not None and family in installed:
        return family
    ui = tokens.FONT_FAMILIES_WINDOWS["ui"]
    return ui if ui in installed else None


def _expert_section(body: tk.Misc, title: str, help_text: str) -> ttk.LabelFrame:
    """A closed section for experts, packed into ``body``: "▸ title ⓘ".

    Returns the frame for its rows; the frame sits in a ``Disclosure`` that
    :meth:`AdvancedDialog._show` opens when a link or the search leads there.
    """
    group = Disclosure(body, title, config={}, key="open")
    head = ttk.Frame(group)
    head.lower(group.header)  # below the title it holds, and before it in the Tab order
    head.pack(fill="x", before=group.header)
    group.header.pack(in_=head, side="left")
    help_icon(head, help_text).pack(side="left", padx=(4, 0))
    group.pack(fill="x", pady=(0, 10))
    return ttk.LabelFrame(group.body)


def _more_options(section: tk.Misc) -> Disclosure:
    """The closed "More options" of an open section; the caller lays it out."""
    return Disclosure(section, _("More options"), config={}, key="open")


def _variable_text(var: tk.Variable) -> str:
    try:
        return str(var.get())
    except (tk.TclError, ValueError):  # a half-typed number
        return ""


def _with_term(term: str, help_text: str) -> str:
    """Hover help that starts with the technical name of the setting: the label
    says it in plain words, and the documentation (and the search) uses the term."""
    return f"{term}\n\n{help_text}"


def _hint_warning(engine: str | None, prompt: str, names: str) -> str:
    ignores_both = engine in ("nvidia_asr", "tinyasr", "kirinki", "google_cloud_stt", "scribe")
    ignored = []
    if ignores_both and prompt.strip():
        ignored.append(_("What it is about (helps with spelling)"))
    if (ignores_both or engine in ("whisper_cpp", "mlx_whisper")) and names.strip():
        ignored.append(_("Names and unusual words"))
    return _("Unavailable: {reason}", reason=", ".join(map(plain, ignored))) if ignored else ""


class AdvancedDialog(tk.Toplevel):
    # Set by _build_prompt_section; None keeps a partly built dialog working (tests).
    _corrections: tk.Text | None = None
    _hint_note: ttk.Label | None = None
    _tiny_language: tk.StringVar | None = None
    _kirinki_language: tk.StringVar | None = None
    _pointer_used = False  # the last input was a mouse press, not a key
    _corrections_shown: str = ""
    #: Tk variables that show something instead of holding a setting (see _edits).
    _NOT_SETTINGS = frozenset({
        "_backend_display", "_model_display", "_denoise_level_display", "_hub_folder_display",
        "_storage_display", "_cloud_test_result", "_gcloud_test_result", "_gcloud_usage_text",
        "_engine_warning_var", "_search_text",
    })

    def __init__(self, app: "App") -> None:
        super().__init__(app)
        # Shown when it is complete: on a slow computer the page was seen being laid out, and a
        # right-to-left one being turned round, for seconds.
        self.withdraw()
        self.app = app
        self._store = distribution.is_store_build()
        self.title(_("Advanced settings"))
        self.transient(app)
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # Escape = the window's X (nothing saved), as in the app's other dialogs.
        self.bind("<Escape>", lambda _e: self._on_close())

        cfg = app.app_config
        self._gpu_temperature_enabled = tk.BooleanVar(value=bool(cfg.get("gpu_temperature_limit_enabled", True)))
        self._gpu_temperature_c = tk.StringVar(value=str(gpu_temperature_ceiling(cfg)))
        self._vad_enabled = tk.BooleanVar(value=bool(cfg.get("vad_enabled", True)))
        self._vad_min_silence = tk.IntVar(value=int(cfg.get("vad_min_silence_ms", 500)))
        self._vad_threshold = tk.DoubleVar(value=float(cfg.get("vad_threshold", 0.5)))
        self._vad_speech_pad = tk.IntVar(value=int(cfg.get("vad_speech_pad_ms", 400)))
        self._initial_prompt = tk.StringVar(value=str(cfg.get("initial_prompt", "")))
        self._hotwords = tk.StringVar(value=str(cfg.get("hotwords", "")))
        self._cookies_browser = tk.StringVar(
            value=cookie_browser_label(cfg.get("cookies_from_browser"))
        )
        # The Download tab has its own copy of this picker and saves it at
        # once; remember what was shown so Save only writes a change made
        # HERE (a stale copy must not undo a pick made there meanwhile).
        self._cookies_browser_initial = self._cookies_browser.get()
        # Video downloader (yt-dlp) updates: "ask" / "auto" / "never".
        from core.yt_dlp_update import update_mode as _yt_dlp_update_mode
        self._yt_dlp_update_mode = tk.StringVar(value=_yt_dlp_update_mode(cfg))
        # Subtitles or transcription for a download to transcribe: "ask" / "captions" / "transcribe".
        from app.dialogs.caption_choice import remembered_choice
        self._caption_choice_var = tk.StringVar(value=remembered_choice(cfg))
        existing_formats = set(cfg.get("output_formats") or ["srt", "json"])
        self._format_vars: dict[str, tk.BooleanVar] = {
            f: tk.BooleanVar(value=(f in existing_formats)) for f in supported_formats()
        }
        existing_sb = set(cfg.get("sponsorblock_categories") or [])
        self._sb_vars: dict[str, tk.BooleanVar] = {
            cat: tk.BooleanVar(value=(cat in existing_sb))
            for cat, _label in _SPONSORBLOCK_CATEGORIES
        }
        self._whisper_model = tk.StringVar(
            value=str(cfg.get("whisper_model") or DEFAULT_MODEL_SLUG)
        )
        self._hub_folder_display = tk.StringVar(value=self._resolved_hub_folder())
        self._storage_display = tk.StringVar(value=cfg.get("storage_folder") or _("Default"))
        # Cloud Speech-to-Text (Google Gemini API) — opt-in, uploads audio.
        self._scribe_key = tk.StringVar(value=str(cfg.get("scribe_api_key") or ""))
        self._cloud_api_key = tk.StringVar(
            value=str(cfg.get("cloud_stt_api_key") or "")
        )
        self._cloud_model = tk.StringVar(
            value=str(cfg.get("cloud_stt_model") or "gemini-3.5-flash")
        )
        self._cloud_test_result = tk.StringVar(value="")
        # Google Cloud Speech-to-Text (service-account JSON) — separate from
        # the Gemini "paste a key" backend above. Uploads audio too.
        self._gcloud_credentials = tk.StringVar(
            value=str(cfg.get("gcloud_stt_credentials_json") or "")
        )
        self._gcloud_batch_mode = tk.BooleanVar(
            value=bool(cfg.get("gcloud_stt_batch_mode", False))
        )
        self._gcloud_bucket = tk.StringVar(
            value=str(cfg.get("gcloud_stt_bucket") or "")
        )
        self._gcloud_diarization = tk.BooleanVar(
            value=bool(cfg.get("gcloud_stt_diarization", False))
        )
        self._gcloud_test_result = tk.StringVar(value="")
        self._gcloud_usage_text = tk.StringVar(value="")
        # NVIDIA Parakeet/FastConformer — LOCAL transformers backend (offline).
        self._nvidia_model_id = tk.StringVar(
            value=str(cfg.get("nvidia_asr_model_id") or "")
        )
        self._tiny_language = tk.StringVar(value=tiny_row(cfg).language)
        self._kirinki_language = tk.StringVar(value=kirinki_row(cfg).language)
        # Backend picker uses a human label internally; map back on save.
        self._backend_display = tk.StringVar(
            value=_BACKEND_VALUE_TO_LABEL.get(
                str(cfg.get("transcribe_backend") or "faster_whisper"),
                _BACKEND_CHOICES[0][0],
            )
        )
        # Deep (import-based) EngineStatus results, filled by probes this
        # dialog fires as the user tries engines, so the combobox markers
        # and the warning row reflect real readiness, not just the cheap
        # credential check.
        self._engine_deep_statuses: dict[str, EngineStatus] = {}
        # A credential typed here but not yet Saved must still be reflected
        # live -- see _effective_config() and _on_credential_field_changed().
        self._scribe_key.trace_add("write", self._on_credential_field_changed)
        self._cloud_api_key.trace_add("write", self._on_credential_field_changed)
        self._gcloud_credentials.trace_add("write", self._on_credential_field_changed)
        self._hallucination_detect = tk.BooleanVar(
            value=bool(cfg.get("hallucination_detect_enabled", True))
        )
        # v0.8 Phase 2 + 3 toggles
        self._demucs_enabled = tk.BooleanVar(
            value=bool(cfg.get("demucs_enabled", False))
        )
        self._denoise_enabled = tk.BooleanVar(
            value=bool(cfg.get("denoise_enabled", False))
        )
        # The stored value ("auto" / "light" / ...); the strength picker
        # shows _denoise_level_display, its label in the interface language.
        self._denoise_level = tk.StringVar(
            value=str(cfg.get("denoise_level", "auto") or "auto")
        )
        self._denoise_level_display = tk.StringVar(
            value=_denoise_level_labels().get(self._denoise_level.get(), self._denoise_level.get())
        )
        self._denoise_level.trace_add("write", self._on_denoise_level_changed)
        self._ai_enabled = tk.BooleanVar(
            value=bool(cfg.get("ai_enabled", False))
        )
        # Which LLM implementation "Enable local LLM" actually turns on —
        # the bundled offline model, or a remote OpenAI-compatible endpoint
        # the user configures themselves. See core/llm.py's
        # build_runner_from_config.
        # Holds the picker LABEL (interface language); _save_and_close maps
        # it back to the stored value with _llm_provider_value().
        self._llm_provider_display = tk.StringVar(
            value=_llm_provider_label(str(cfg.get("llm_provider") or "local"))
        )
        self._llm_remote_base_url = tk.StringVar(
            value=str(cfg.get("llm_remote_base_url") or "https://api.openai.com/v1")
        )
        self._llm_remote_api_key = tk.StringVar(
            value=str(cfg.get("llm_remote_api_key") or "")
        )
        self._llm_remote_model = tk.StringVar(
            value=str(cfg.get("llm_remote_model") or "")
        )
        self._auto_chapters_enabled = tk.BooleanVar(
            value=bool(cfg.get("auto_chapters_enabled", True))
        )
        # Word-timing refinement: a plain on/off checkbox for what config
        # stores as alignment="stable_ts" / "none".
        self._alignment_enabled = tk.BooleanVar(
            value=str(cfg.get("alignment") or "none") == "stable_ts"
        )
        # GPU batch size has no control in this dialog any more; "Restore
        # transcription defaults" sets this so Save still resets it.
        self._reset_hidden_tuning = False
        self._telemetry_opt_in = tk.BooleanVar(
            value=bool(cfg.get("telemetry_opt_in", False))
        )
        # Work offline (core.offline); also File → Work offline.
        self._work_offline = tk.BooleanVar(value=offline.flag_from(cfg))
        if isinstance(cfg, LoadedConfig):
            # Workers read the saved switch per job, including changes by
            # other windows. Refresh its save baseline along with the value.
            sync_from_disk(cfg, ("prevent_idle_sleep",))
        self._prevent_idle_sleep = tk.BooleanVar(value=cfg.get("prevent_idle_sleep", True))
        # Updates: True = tell me about a new version (default), False = off.
        self._update_check_enabled = tk.BooleanVar(
            value=bool(cfg.get("update_check_enabled", True))
        )
        # _save_and_close writes a switch only when it changed here: File >
        # Work offline (or another window) may change one while this dialog
        # is open, and Save must not put the old value back.
        self._switches_at_open = {
            "telemetry_opt_in": bool(self._telemetry_opt_in.get()),
            offline.CONFIG_KEY: bool(self._work_offline.get()),
            "prevent_idle_sleep": bool(self._prevent_idle_sleep.get()),
            "update_check_enabled": bool(self._update_check_enabled.get()),
        }
        # Interface language: the picker shows a label (a language's own name); config stores
        # "auto" or a code. Save writes it only when the pick changed here.
        ui_language = cfg.get("ui_language", _UI_LANGUAGE_AUTO)
        self._ui_language_choices = _ui_language_choices(ui_language)
        shown = _ui_language_index(self._ui_language_choices, ui_language) or 0
        self._ui_language_display = tk.StringVar(value=self._ui_language_choices[shown][0])
        self._ui_language_at_open = self._ui_language_display.get()
        self._theme = tk.StringVar(value=str(cfg.get("theme") or "light"))
        self._theme_at_open = self._theme.get()
        self._minimise_to_tray = tk.BooleanVar(
            value=bool(cfg.get("minimise_to_tray", False))
        )
        self._tts_no_text_limit = tk.BooleanVar(
            value=cfg.get(tts_plan.NO_LIMIT_KEY) is True
        )
        self._subtitle_edit_path = tk.StringVar(
            value=str(cfg.get(subtitle_edit.CONFIG_KEY) or "")
        )
        self._obsidian_vault_dir = tk.StringVar(
            value=str(cfg.get("obsidian_vault_dir") or "")
        )
        self._finish_webhook_url = tk.StringVar(
            value=str(cfg.get("finish_webhook_url") or "")
        )
        self._finish_webhook_secret = tk.StringVar(
            value=str(cfg.get("finish_webhook_secret") or "")
        )
        self._finish_webhook_include_text = tk.BooleanVar(
            value=cfg.get("finish_webhook_include_text") is True
        )
        self._watched_folder = tk.StringVar(
            value=str(cfg.get("watched_folder") or "")
        )
        self._watched_folder_enabled = tk.BooleanVar(
            value=bool(cfg.get("watched_folder_enabled", False))
        )

        self._build()
        self._edits_at_open = self._edits()
        rtl_layout.mirror_window(self)

        self.update_idletasks()

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        # The usable area: on Windows the monitor's work area, so the taskbar
        # never covers Save/Cancel; elsewhere the whole screen.
        area_x, area_y, area_w, area_h, _exact = work_area(self)
        if area_w <= 0 or area_h <= 0:
            area_x, area_y, area_w, area_h = 0, 0, screen_w, screen_h

        # The opening size; people can make it larger, and smaller down to the
        # minimum (the page scrolls, and its rows are checked at that width).
        # Never beyond the usable area: on macOS the screen height still counts
        # the menu bar and the Dock, and the title bar comes on top of the
        # requested height -- with only 80 px spare, Save/Cancel ended up under
        # the Dock on a 1280x800 screen.
        width, height = scaled_size(self, 1000, 760)
        if sys.platform == "darwin":
            height = min(height, screen_h - 140)

        over = None
        if self.app.winfo_viewable():
            over = (self.app.winfo_rootx(), self.app.winfo_rooty(),
                    self.app.winfo_width(), self.app.winfo_height())
        x, y = centred_position(over, (width, height), (area_x, area_y, area_w, area_h),
                                scaled(self, 32))
        if sys.platform == "darwin":
            y = min(y, 30)  # just below the menu bar, clear of the Dock

        self.geometry(f"{width}x{height}+{x}+{y}")
        least_w, least_h = scaled_size(self, 900, 480)
        self.minsize(min(width, least_w), min(height, least_h))
        self.update_idletasks()
        self.deiconify()
        self.grab_set()

        if self._store:
            return

        # Auto-verify the Google Cloud key on open so the user can see at a
        # glance that the configured key works — no need to click "Test
        # connection". Only while Google Cloud is the picked engine (its
        # section is hidden otherwise): the test can trigger a one-time
        # google-cloud library install, which someone who has switched to
        # another engine must not pay for just by opening this dialog. Runs
        # on a daemon thread via _test_gcloud_connection; deferred so the
        # window is mapped first.
        try:
            from core.backends.availability import has_gcloud_key

            if (
                self._selected_backend() == "google_cloud_stt"
                and has_gcloud_key(self.app.app_config)
            ):
                self.after(250, self._test_gcloud_connection)
        except Exception:  # noqa: BLE001
            pass

    def _build(self) -> None:
        main = ttk.Frame(self)
        main.pack(fill="both", expand=True)

        # Scrollable content area
        content_container = ttk.Frame(main, padding=(px(12), 0, 0, 0))
        content_container.pack(fill="both", expand=True)

        # Quick-nav sidebar — each entry jumps the canvas straight to that
        # section. The links are (re)built by _refresh_nav(), because the
        # set of visible sections follows the Engine picker (only the
        # picked engine's own setup section is shown).
        # Mirrored, the container's margin is on the far side and Tk draws shaped Persian
        # text a few pixels wider than it measures: keep a margin at the window's edge.
        nav = ttk.Frame(content_container, width=text_px(self, 132),
                        padding=(0, 0, px(6), 0) if rtl_layout.active() else 0)
        nav.pack(side="left", fill="y", padx=(0, 6))
        nav.pack_propagate(False)
        ttk.Label(
            nav, text=_("Jump to"), font=fonts.font(nav, "strong"),
        ).pack(anchor="w", pady=(0, 6))
        self._nav_frame = nav
        self._nav_links: list[tk.Widget] = []

        canvas = tk.Canvas(content_container, highlightthickness=0)
        # Keep a handle so _teardown_mousewheel can drop the global
        # bind_all on close (the <Leave> unbind only fires while the dialog
        # stays open — closing with the pointer over the canvas would
        # otherwise leave a bind_all pointing at a destroyed widget).
        self._scroll_canvas = canvas
        scrollbar = ttk.Scrollbar(
            content_container,
            orient="vertical",
            command=canvas.yview,
        )

        body = ttk.Frame(canvas, padding=(12, 4, 12, 12))
        self._scroll_body = body

        body.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )

        body_window = canvas.create_window((0, 0), window=body, anchor="nw")
        # Keep the page exactly as wide as the visible area. Left at its own
        # requested width (~1030 px) it overflowed the ~950 px viewport of
        # the 1100 px window (the "Jump to" sidebar takes the rest), cutting
        # buttons off at the right edge -- the default size on a 1366 px
        # laptop screen. Pinned to the canvas width, the stretchy grid
        # columns shrink instead.
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(body_window, width=e.width),
        )

        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        steps = WheelSteps()

        def _on_mousewheel(event: "tk.Event[Any]") -> None:
            canvas.yview_scroll(steps(event), "units")

        bind_wheel_while_inside(canvas, _on_mousewheel, body)

        # Sections, top to bottom: the everyday ones, open, then the closed
        # expert ones. The three per-engine setup sections are only ever packed
        # by _sync_engine_sections, right below "Model & engine" — someone on
        # the default Faster-Whisper engine never sees the Gemini / Google
        # Cloud / Parakeet setup.
        misc = self._build_misc_section(body)
        outputs = self._build_outputs_section(body)
        engine = self._build_engine_section(body)
        if self._store:
            # Do not construct the optional sections, start probes or leave
            # links to controls that cannot be used in this distribution.
            self._engine_section = engine
            self._engine_setup_frames: dict[str, tk.Widget] = {}
            self._nav_targets: list[tuple[str, tk.Widget]] = [
                (N_("App behaviour"), misc),
                (N_("Output formats"), outputs),
                (N_("Model & engine"), engine),
                (N_("Silence & noise"), self._build_noise_section(body)),
                (N_("Watched folder"), self._build_watch_section(body)),
                (N_("Names and unusual words"), self._build_prompt_section(body)),
            ]
            self._sync_model_picker_engine_state()
            self._refresh_nav()
        else:
            self._build_full_sections(body, misc, outputs, engine)
        # Tab to a control below the fold scrolls it into view.
        self.bind("<FocusIn>", self._on_focus_in, add="+")
        self.bind("<ButtonPress>", lambda _e: self._set_pointer_used(True), add="+")
        self.bind("<KeyPress>", lambda _e: self._set_pointer_used(False), add="+")

        buttons = ttk.Frame(main, padding=(px(12), px(8)))
        # Packed at the bottom before the scroll area, so a short window
        # squeezes the scrolling content, never the Save/Cancel row.
        buttons.pack(side="bottom", fill="x", before=content_container)
        search = ttk.Frame(main, padding=(px(12), px(8)))
        search.pack(side="top", fill="x", before=content_container)
        self._build_search(search)
        dock_notices(self, "pack", in_=main, side="bottom", fill="x", before=content_container)
        pack_dialog_buttons(
            ttk.Button(buttons, text=_("Save"), command=self._save_and_close, style="Accent.TButton"),
            ttk.Button(buttons, text=_("Cancel"), command=self._on_close),
        )
        ttk.Button(
            buttons, text=_("Restore transcription defaults"),
            command=self._on_restore_defaults,
        ).pack(side="left")
        if self._store:
            return
        help_icon(
            buttons,
            _("Puts back the defaults of how a recording is transcribed: silence "
              "skipping, noise reduction, voice separation, doubtful lines, word times, "
              "chapters, the GPU temperature limit and the GPU batch size. Your model, "
              "formats, folders, words and accounts stay as they are. Nothing is saved "
              "until you click Save."),
        ).pack(side="left", padx=(4, 0))

    def _build_full_sections(
        self, body: ttk.Frame, misc: ttk.LabelFrame, outputs: ttk.LabelFrame, engine: ttk.LabelFrame,
    ) -> None:
        # The cloud engines are optional extras almost nobody uses (they
        # upload audio): their setup is a single pale, collapsed line that
        # opens on click, even while that engine is picked (owner request).
        scribe, holder = collapsible_section(body, _("ElevenLabs Scribe"))
        ttk.Label(holder, text=_("API key")).pack(side="left", padx=8, pady=4)
        ttk.Entry(holder, textvariable=self._scribe_key, show="*", width=52).pack(
            side="left", fill="x", expand=True, padx=8, pady=4,
        )
        gemini, gemini_holder = collapsible_section(
            body, _("Gemini cloud setup (optional — uploads audio to Google)"),
        )
        self._build_gemini_frame(gemini_holder).pack(fill="x")
        gcloud, gcloud_holder = collapsible_section(
            body, _("Google Cloud Speech-to-Text setup (optional — uploads audio)"),
        )
        self._build_gcloud_frame(gcloud_holder).pack(fill="x")
        nvidia = self._build_nvidia_frame(body)
        tiny = self._build_tinyasr_frame(body)
        kirinki = self._build_tinyasr_frame(body, kirinki=True)
        noise = self._build_noise_section(body)
        watch = self._build_watch_section(body)
        prompt = self._build_prompt_section(body)
        ai = self._build_ai_section(body)
        download = self._build_download_section(body)

        self._engine_section = engine
        self._engine_setup_frames = {
            "scribe": scribe,
            "cloud_stt": gemini,
            "google_cloud_stt": gcloud,
            "nvidia_asr": nvidia,
            "tinyasr": tiny,
            "kirinki": kirinki,
        }
        # "Jump to" links in on-screen order; hidden sections are skipped.
        # The labels are English keys (_NAV_GROUP_CAPTIONS looks them up);
        # _refresh_nav shows them translated.
        self._nav_targets = [
            (N_("App behaviour"), misc),
            (N_("Output formats"), outputs),
            (N_("Model & engine"), engine),
            (N_("ElevenLabs Scribe"), scribe),
            (N_("Gemini setup"), gemini),
            (N_("Google Cloud setup"), gcloud),
            (N_("Parakeet setup"), nvidia),
            (N_("Silence & noise"), noise),
            (N_("Watched folder"), watch),
            (N_("Names and unusual words"), prompt),
            (N_("AI Tools"), ai),
            (N_("Downloads"), download),
        ]
        self._sync_engine_sections()

    def _refresh_nav(self) -> None:
        """(Re)build the "Jump to" links for the sections currently shown.

        Each link opens its section (see :meth:`_show`) and scrolls to it.
        """
        nav = self._nav_frame
        for widget in self._nav_links:
            widget.destroy()
        self._nav_links = []

        for label, frame in self._nav_targets:
            if frame.winfo_manager() != "pack":
                continue  # the setup section of an engine that isn't picked
            caption = _NAV_GROUP_CAPTIONS.get(label)
            if caption:
                separator = ttk.Separator(nav, orient="horizontal")
                separator.pack(fill="x", pady=(8, 4))
                caption_label = ttk.Label(
                    nav, text=translate(caption), foreground=tokens.themed(tokens.TEXT_MUTED),
                    font=fonts.font(nav, "caption"),
                )
                caption_label.pack(**rtl_layout.pack_kw(caption_label, anchor="w", pady=(0, 2)))
                self._nav_links += [separator, caption_label]
            muted = bool(getattr(frame, "muted", False))
            link = ttk.Label(
                nav, text=translate(label),
                foreground=tokens.themed(tokens.TEXT_MUTED) if muted else tokens.themed(tokens.LINK),
                wraplength=text_px(self, 122), **rtl_layout.text_kw(nav, justify="left"),
            )
            link.pack(**rtl_layout.pack_kw(link, anchor="w", pady=2, fill="x"))
            make_link(link, lambda f=frame: self._show(f))
            self._nav_links.append(link)

    # -- finding a setting --------------------------------------------------

    def _show(self, target: tk.Misc, *, margin: int = 0) -> None:
        """Open every closed group around ``target`` and scroll it into view, ``margin``
        pixels below the top."""
        widget: Any = target
        while widget is not None and widget is not self:
            if isinstance(widget, Disclosure):
                widget.set_open(True)
            elif callable(getattr(widget, "is_open", None)) and not widget.is_open():
                widget.toggle()  # a cloud setup (tooltip.collapsible_section)
            widget = widget.master
        self._scroll_to(target, margin)

    def show_section(self, label: str) -> None:
        """Open the section with this English "Jump to" name; nothing when it is not shown."""
        for name, frame in self._nav_targets:
            if name == label and frame.winfo_manager():
                self._show(frame)

    def _scroll_to(self, target: tk.Misc, margin: int) -> None:
        canvas, body = self._scroll_canvas, self._scroll_body
        self.update_idletasks()  # the heights after a group opened
        canvas.configure(scrollregion=canvas.bbox("all"))
        top = target.winfo_rooty() - body.winfo_rooty() - margin
        canvas.yview_moveto(max(0, top) / max(body.winfo_height(), 1))

    def _set_pointer_used(self, used: bool) -> None:
        self._pointer_used = used

    def _on_focus_in(self, event: "tk.Event[Any]") -> None:
        """Keep the control that has the keyboard inside the visible part of the page.

        Not after a mouse press: the page would move away under the pointer and the click with it.
        """
        widget, canvas = event.widget, self._scroll_canvas
        if self._pointer_used or not str(widget).startswith(f"{canvas}."):
            return
        top = widget.winfo_rooty() - canvas.winfo_rooty()
        if top < 0 or top + widget.winfo_height() > canvas.winfo_height():
            self._scroll_to(widget, canvas.winfo_height() // 3)

    def _build_search(self, bar: ttk.Frame) -> None:
        """The search box: typing shows the first setting that matches, Enter the next one."""
        self._search_text = tk.StringVar()
        self._search_hits: list[tk.Misc] = []
        ttk.Label(bar, text=_("Search:")).pack(side="left")
        entry = self._search_entry = ttk.Entry(bar, textvariable=self._search_text, width=30)
        entry.pack(side="left", padx=(6, 8))
        self._search_note = ttk.Label(bar, foreground=tokens.themed(tokens.TEXT_MUTED))
        self._search_note.pack(side="left")
        # A 3 px bar beside the setting that was found.
        self._search_mark = tk.Frame(self._scroll_body, width=px(3), background=tokens.themed(tokens.LINK))
        self._search_text.trace_add("write", lambda *_a: self._find_setting())
        entry.bind("<Return>", lambda _e: self._find_setting(following=True))
        entry.bind("<Escape>", self._clear_search)
        self.bind("<Control-f>", lambda _e: entry.focus_set())
        if sys.platform == "darwin":
            self.bind("<Command-f>", lambda _e: entry.focus_set())
        entry.focus_set()

    def _clear_search(self, _event: object = None) -> str | None:
        if not self._search_text.get():
            return None  # Escape closes the window, as everywhere else in it
        self._search_text.set("")
        return "break"

    def _find_setting(self, *, following: bool = False) -> None:
        words = _sort_text(self._search_text.get()).split()
        self._search_mark.place_forget()
        if not following:
            texts = list(self._settings_texts(self._scroll_body)) if words else []
            # What a setting is called counts before what its help says about it.
            texts.sort(key=lambda entry: entry[1])
            self._search_hits = list(dict.fromkeys(
                widget for text, _rank, widget in texts if all(_word_in(word, _sort_text(text)) for word in words)))
        elif self._search_hits:
            self._search_hits.append(self._search_hits.pop(0))
        self._search_note.configure(text=_("No match") if words and not self._search_hits else "")
        if not self._search_hits:
            return
        hit = self._search_hits[0]
        self._show(hit, margin=self._scroll_canvas.winfo_height() // 3)
        side: dict[str, Any] = {"relx": 1.0, "x": px(3)} if rtl_layout.active() else {"x": -px(6)}
        self._search_mark.place(in_=hit, y=0, relheight=1.0, **side)
        self._search_mark.lift()

    def _settings_texts(self, parent: tk.Misc) -> "Iterator[tuple[str, int, tk.Misc]]":
        """(text, rank, widget to show) of everything on the page, closed groups included; rank
        0 = its label, 1 = its technical name (the first line of the help), 2 = the help.
        Rows that are hidden because they do not apply (another engine's setup) are left out.
        ``plain``: on Linux a widget holds a right-to-left text shaped, not as it is typed."""
        foldable = isinstance(parent, Disclosure) or callable(getattr(parent, "is_open", None))
        for child in parent.winfo_children():
            if child is self._hint_note:  # Repeats field labels and may disappear between hits.
                continue
            if isinstance(child, (tk.Toplevel, tk.Menu)) or not (child.winfo_manager() or foldable):
                continue
            help_text = getattr(child, "help_text", None)
            if help_text is not None:
                text = plain(cast(str, help_text() if callable(help_text) else help_text))
                term, _gap, explanation = text.partition("\n\n")
                shown = self._explained_by(child)
                if explanation:
                    yield term, 1, shown
                yield text, 2, shown
            elif isinstance(child, ttk.Combobox):
                yield " ".join(plain(str(value)) for value in child.cget("values")), 2, child
            elif isinstance(child, (ttk.Label, ttk.Button, ttk.Checkbutton, ttk.Radiobutton)):
                # The translated label can be a compound (German Oberflächensprache).
                label = plain(str(child.cget("text")))
                if child is self._language_label:
                    label += " " + plain(_("Language"))
                yield label, 0, child
            yield from self._settings_texts(child)

    @staticmethod
    def _explained_by(sign: tk.Widget) -> tk.Misc:
        """The setting a help sign stands beside: the first control of its row."""
        master: Any = sign.master
        if sign.winfo_manager() == "grid":
            row = master.grid_slaves(row=sign.grid_info()["row"])[::-1]  # oldest first
        else:
            row = master.pack_slaves()
        return next((widget for widget in row if widget is not sign), sign)

    # -- unsaved changes ----------------------------------------------------

    def _edits(self) -> dict[str, Any]:
        """Every setting as the dialog holds it now; two calls differ when something was
        edited. Collected from the Tk variables, so a new setting is covered by itself."""
        values: dict[str, Any] = {}
        for name, value in vars(self).items():
            if isinstance(value, tk.Variable) and name not in self._NOT_SETTINGS:
                values[name] = _variable_text(value)
            elif isinstance(value, dict):
                values.update((f"{name}.{key}", _variable_text(var))
                              for key, var in value.items() if isinstance(var, tk.Variable))
            elif isinstance(value, tk.Text):
                values[name] = value.get("1.0", "end-1c")
        # The labels of these two pickers change by themselves (a download, a probe).
        values["engine"] = self._selected_backend()
        values["model"] = self._model_label_to_slug.get(self._model_display.get())
        values["reset"] = self._reset_hidden_tuning
        return values


    def _selected_backend(self) -> str:
        """The engine currently picked in this dialog's Engine combobox
        (not necessarily saved yet).

        The combobox label may carry the ``⚠`` marker, so the
        parse goes through the shared label helper instead of the plain
        label→value map (which only knows unmarked labels).
        """
        value = engine_value_for_label(self._backend_display.get())
        return value or "faster_whisper"

    def _sync_engine_sections(self) -> None:
        """Show only the setup the engine picked in this dialog needs.

        The Gemini / Google Cloud / NVIDIA Parakeet sections are packed
        directly under "Model & engine" while their engine is picked and
        hidden otherwise, and the whisper.cpp model button only shows for
        whisper.cpp. Hiding is purely visual: every field keeps its value
        and is saved exactly as before. Also refreshes the availability
        markers / warning row for the new pick, greys the Whisper-model
        picker out when the engine can't use it, and starts a deep probe so
        the warning is based on a real check. Never raises — it runs from a
        Tk callback, where an exception surfaces as a cryptic error dialog.
        """
        try:
            selected = self._selected_backend()
            for value, frame in self._engine_setup_frames.items():
                shown = frame.winfo_manager() == "pack"
                if value == selected and not shown:
                    frame.pack(fill="x", pady=(0, 14), after=self._engine_section)
                elif value != selected and shown:
                    frame.pack_forget()
            if selected == "whisper_cpp":
                self._whisper_cpp_btn.grid()
            else:
                self._whisper_cpp_btn.grid_remove()
            if selected == "whisper_cpp" and self._graphics_supported:
                self._graphics_row.grid()
            else:
                self._graphics_row.grid_remove()
            self._refresh_engine_combo_values()
            self._refresh_engine_warning()
            self._refresh_model_picker_labels()
            self._probe_selected_engine()
            self._refresh_nav()
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync engine setup sections", exc_info=True)

    def _effective_config(self) -> dict[str, Any]:
        """The app config overlaid with this dialog's own live, unsaved
        field edits.

        The readiness checks below must see a credential the user just
        typed, before Save — otherwise they show a stale "unavailable"
        verdict that contradicts the "Test key" button on the same screen,
        which already reads these fields live.
        """
        cfg = dict(self.app.app_config)
        if (scribe_key := getattr(self, "_scribe_key", None)) is not None:
            cfg["scribe_api_key"] = scribe_key.get().strip()
        cfg["cloud_stt_api_key"] = self._cloud_api_key.get().strip()
        cfg["gcloud_stt_credentials_json"] = self._gcloud_credentials.get().strip()
        tiny_language = getattr(self, "_tiny_language", None)
        if tiny_language is not None:
            cfg[TINY_LANGUAGE_KEY] = tiny_language.get()
        return cfg

    def _on_credential_field_changed(self, *_args: object) -> None:
        """Live trace on the Gemini / Google-Cloud credential fields.

        A cached deep verdict for these two engines was computed before this
        keystroke, so it no longer reflects reality — drop it and re-render
        from the fields as they stand right now (cheap, synchronous; the
        next dialog interaction re-triggers a fresh deep probe if needed).
        """
        try:
            self._engine_deep_statuses.pop("scribe", None)
            self._engine_deep_statuses.pop("cloud_stt", None)
            self._engine_deep_statuses.pop("google_cloud_stt", None)
            self._refresh_engine_combo_values()
            self._refresh_engine_warning()
        except Exception:  # noqa: BLE001
            logger.debug("Could not react to a credential field edit", exc_info=True)

    def _refresh_engine_combo_values(self) -> None:
        """Re-render engine labels (cheap + any cached deep results), keeping
        the current pick selected by value."""
        combo = getattr(self, "_engine_combo", None)
        if combo is None:
            return
        try:
            options = engine_options(
                self._effective_config(),
                deep=False,
                statuses=self._engine_deep_statuses,
            )
            combo.configure(values=[o.display_label for o in options])
            combo.configure(
                state="readonly" if any(not o.blocked for o in options) else "disabled"
            )
            current = self._selected_backend()
            for opt in options:
                if (
                    opt.value == current
                    and self._backend_display.get() != opt.display_label
                ):
                    self._backend_display.set(opt.display_label)
                    break
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh engine combo values", exc_info=True)

    def _engine_status_for_selected(self) -> EngineStatus:
        """Cached deep status of the current pick, else its cheap status."""
        value = self._selected_backend()
        cached = self._engine_deep_statuses.get(value)
        if cached is not None:
            return cached
        return engine_status(value, self._effective_config(), deep=False)

    def _refresh_engine_warning(self) -> None:
        """Show/hide the reason row under the Engine picker.

        The reason text matches the Transcribe tab's status line exactly;
        this dialog additionally shows the per-engine setup section right
        below, so it doesn't need the "go to Advanced settings" pointer.
        """
        try:
            self._set_engine_warning(self._engine_status_for_selected())
        except Exception:  # noqa: BLE001
            logger.debug("Could not refresh engine warning", exc_info=True)

    def _set_engine_warning(self, st: EngineStatus) -> None:
        label = getattr(self, "_engine_warning", None)
        var = getattr(self, "_engine_warning_var", None)
        if label is None or var is None:
            return
        # A model that downloads by itself is no warning: the picker above marks it.
        waits = st.value in _WHISPER_CATALOG_ENGINES and not st.blocked
        text = "" if st.ready or waits else format_engine_status(st, action_hint="")
        # The shared status says "... in Advanced settings" (right on the
        # Transcribe tab); inside this dialog point at the setup line.
        if text and st.value in ("tinyasr", "kirinki") and st.detail:
            detail = shown_error(st.detail)
            text = i18n.with_mark("⚠", st.detail if detail == st.detail else detail)
        text = text.replace(" in Advanced settings", " (open its setup line below)")
        try:
            var.set(text)
            if text:
                label.grid()
            else:
                label.grid_remove()
        except tk.TclError:
            pass

    def _probe_selected_engine(self) -> None:
        """Deep-probe the picked engine on a daemon thread, via the App.

        The cheap status above paints immediately; the deep probe refines
        the warning + combobox marker once installs/credentials are really
        checked. Silently skipped when the hosting object has no probe
        helper (bare test doubles) — never a hard dependency.
        """
        probe = getattr(self.app, "probe_engine_status", None)
        if not callable(probe):
            return
        value = self._selected_backend()
        try:
            probe(
                value,
                lambda st: self._apply_engine_probe(value, st),
                cfg=self._effective_config(),
            )
        except Exception:  # noqa: BLE001
            logger.debug("Engine probe dispatch failed", exc_info=True)

    def _apply_engine_probe(self, value: str, st: EngineStatus) -> None:
        """Tk-main-thread sink for a finished deep probe (stale-race safe)."""
        try:
            if not self.winfo_exists():
                return
        except Exception:  # noqa: BLE001
            return
        if self._selected_backend() != value:
            return
        self._engine_deep_statuses[value] = st
        self._refresh_engine_combo_values()
        self._set_engine_warning(st)

    def _sync_model_picker_engine_state(self) -> None:
        """Grey out the Whisper-model picker unless Faster-Whisper is picked.

        The model catalog only drives Faster-Whisper; whisper.cpp, NVIDIA
        Parakeet and the cloud engines each use their own model, so leaving
        the picker live would let the user "change" something the next
        transcription silently ignores. The hover reason explains it.
        """
        combo = getattr(self, "_model_combo", None)
        if combo is None:
            return
        try:
            enabled = self._selected_backend() in _WHISPER_CATALOG_ENGINES
            combo.configure(state="readonly" if enabled else "disabled")
            slug = self._model_label_to_slug.get(self._model_display.get())
            downloadable = enabled and slug and not self._model_downloaded(slug)
            self._download_button.configure(state="normal" if downloadable else "disabled")
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync model picker state", exc_info=True)

    def _model_picker_disabled_reason(self) -> str:
        """Explain a disabled picker or show the full selected Aqua label."""
        combo = getattr(self, "_model_combo", None)
        if combo is None:
            return ""
        try:
            if str(combo.cget("state")) != "disabled":
                return combo.get() if sys.platform == "darwin" else ""
        except Exception:  # noqa: BLE001
            return ""
        value = self._selected_backend()
        engine_label = _BACKEND_VALUE_TO_LABEL.get(value, value)
        return _(
            "The {engine} engine uses its own model. This picker only "
            "applies to the Faster-Whisper engine, so a change here would "
            "have no effect.",
            engine=engine_label,
        )

    def _use_groq_preset(self) -> None:
        """Fill the remote Base URL and model with Groq's; both stay editable."""
        from core import llm as _llm
        self._llm_remote_base_url.set(_llm.GROQ_BASE_URL)
        self._llm_remote_model.set(_llm.GROQ_MODEL)

    def _sync_llm_provider_rows(self) -> None:
        """Show only the AI Layer rows the picked LLM provider uses: the
        model download for Local, the endpoint/key/model fields for Remote.

        Purely visual (hidden fields keep their values and still save).
        Never raises — runs from a Tk callback.
        """
        try:
            remote = _llm_provider_value(self._llm_provider_display.get() or "") == "remote"
            for widget in self._llm_remote_widgets:
                if remote:
                    widget.grid()
                else:
                    widget.grid_remove()
            for widget in self._llm_local_widgets:
                if remote:
                    widget.grid_remove()
                else:
                    widget.grid()
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync LLM provider rows", exc_info=True)

    def _build_engine_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Model & engine": the Whisper model and the graphics card; under More
        options which engine runs it, where downloaded models live, the
        temperature limit and the optional word-timing pass."""
        engine = ttk.LabelFrame(body, text=_("Model & engine")) if self._store else section_labelframe(
            body, _("Model & engine"),
            _("Which Whisper model and engine run the transcription, where "
            "downloaded models are kept, and an optional word-timing "
            "refinement pass. An engine that needs a key or its own "
            "download gets a setup section right below this one once "
            "picked."),
        )
        engine.pack(fill="x", pady=(0, 14))
        engine.columnconfigure(1, weight=1)

        # Model picker (v0.8) — slug → catalog entry. The catalog is the
        # MERGED config catalog (built-in MODEL_REGISTRY + any models the
        # online/local config adds under ``model_catalog``), so a new model
        # can ship without an app update. Changing the picker rewrites
        # cfg["model"] + cfg["model_path"] in _save_and_close so ensure_model
        # downloads the new variant on the next transcription.
        ttk.Label(engine, text=_("Whisper model")).grid(
            row=0, column=0, sticky="w", padx=8, pady=4
        )
        # Augment each model's label with its on-disk status so the user
        # can see which models are already downloaded vs. which will
        # download (the ~size is already in the label) on first use.
        labeled = [
            (slug, _model_choice_label(
                localize_model_label(self.app.app_config, slug, base), self._model_downloaded(slug)))
            for slug, base in catalog_models(self.app.app_config)
        ]
        self._model_slug_to_label = {slug: lbl for slug, lbl in labeled}
        self._model_label_to_slug = {lbl: slug for slug, lbl in labeled}
        current_label = self._model_slug_to_label.get(
            self._whisper_model.get(), self._whisper_model.get()
        )
        self._model_display = tk.StringVar(value=current_label)
        self._model_combo = ttk.Combobox(
            engine,
            textvariable=self._model_display,
            state="readonly",
            values=[lbl for _slug, lbl in labeled],
            width=40,
        )
        self._model_combo.grid(row=0, column=1, sticky="ew", padx=8, pady=4)
        # Hover reason while the picker is greyed out under a non-Faster-
        # Whisper engine (see _sync_model_picker_engine_state).
        bind_tooltip(self._model_combo, self._model_picker_disabled_reason)
        ttk.Button(
            engine, text="?", width=3, command=self._show_model_info,
        ).grid(row=0, column=2, sticky="w", padx=(0, 8), pady=4)
        self._download_button = ttk.Button(
            engine, text=_("Save and download"), command=self._download_selected_model,
        )
        self._download_button.grid(row=0, column=3, sticky="w", padx=(0, 8), pady=4)
        self._model_combo.bind("<<ComboboxSelected>>", lambda _event: self._sync_model_picker_engine_state())

        # Model folder (v0.9) — where the picker above actually downloads
        # to / reads from. Reuses HubSetupDialog (first-run's own picker)
        # so "change it later" and "pick it at first launch" share one
        # implementation instead of two folder-writability code paths.
        more = _more_options(engine)
        more.grid(row=2, column=0, columnspan=4, sticky="ew", padx=8, pady=(4, 6))
        options = more.body
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text=_("Model folder")).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        folder_row = ttk.Frame(options)
        folder_row.grid(row=1, column=1, columnspan=2, sticky="ew", padx=8, pady=4)
        ttk.Entry(
            folder_row, textvariable=self._hub_folder_display, state="readonly",
        ).pack(side="left", fill="x", expand=True)
        if self._store:
            return engine
        ttk.Button(
            folder_row, text=_("Change..."), command=self._change_model_folder,
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            folder_row, text=folder_label(_("Open folder"), _("Open Model Folder in Finder")),
            command=self._open_model_folder,
        ).pack(side="left", padx=(6, 0))
        help_icon(
            options,
            _("Where downloaded model files are stored (faster-whisper, "
            "whisper.cpp, MLX). Change it to send future "
            "downloads to a different drive -- for example one with more "
            "free space. Changing this does NOT move models you've "
            "already downloaded; point it at a folder that already has "
            "them to reuse it without re-downloading."),
        ).grid(row=1, column=3, sticky="w", padx=(0, 8), pady=4)

        ttk.Label(options, text=_("Engine")).grid(row=2, column=0, sticky="w", padx=8, pady=4)
        backend_combo = ttk.Combobox(
            options,
            textvariable=self._backend_display,
            state="readonly",
            values=[
                opt.display_label
                for opt in engine_options(self.app.app_config, deep=False)
            ],
            width=40,
        )
        backend_combo.grid(row=2, column=1, sticky="ew", padx=8, pady=4)
        self._engine_combo = backend_combo
        backend_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._sync_engine_sections()
        )
        # Only shown while whisper.cpp is picked (see _sync_engine_sections).
        self._whisper_cpp_btn = ttk.Button(
            options, text=_("Get whisper.cpp model..."),
            command=self._download_whisper_cpp_model,
        )
        self._whisper_cpp_btn.grid(row=2, column=2, sticky="w", padx=8, pady=4)
        help_icon(
            options,
            _("Which engine runs the transcription. Faster-Whisper is the "
            "default; whisper.cpp helps on low-end CPUs. The two cloud "
            "engines and NVIDIA Parakeet need a one-time setup, which "
            "appears right below this section once you pick one. An engine "
            "that cannot run until you set it up is marked "
            "'⚠' here."),
        ).grid(row=2, column=3, sticky="w", padx=(0, 8), pady=4)

        # Availability warning for the picked engine — mirrors the Transcribe
        # tab's status line, phrased for this dialog ("below" = the engine's
        # own setup section). Hidden while the pick is fully ready.
        self._engine_warning_var = tk.StringVar(value="")
        self._engine_warning = ttk.Label(
            options,
            textvariable=self._engine_warning_var,
            foreground=tokens.themed(tokens.WARNING_TEXT),
            wraplength=px(560),
            justify="left",
        )
        self._engine_warning.grid(
            row=3, column=0, columnspan=4, sticky="w", padx=8, pady=(0, 4)
        )
        self._engine_warning.grid_remove()

        from app.widgets.hardware_wizard import graphics_offer
        from core.backends import vulkan_probe

        self._graphics_supported = vulkan_probe.supported()
        self._graphics_original = self._graphics_supported and vulkan_probe.enabled()
        self._graphics = tk.BooleanVar(value=self._graphics_original)
        self._graphics_progress: tk.Toplevel | None = None
        self._graphics_row = ttk.Frame(options)
        self._graphics_row.grid(row=4, column=0, columnspan=4, sticky="ew", padx=8, pady=4)
        self._graphics_btn = ttk.Button(
            self._graphics_row, command=self._try_graphics,
            text=_("Use the processor instead") if self._graphics_original else graphics_offer(),
        )
        self._graphics_btn.pack(anchor="w")
        self._graphics_note = ttk.Label(
            self._graphics_row, wraplength=px(560), justify="left",
            text=_("Graphics chip on (experimental)") if self._graphics_original else "",
        )
        self._graphics_note.pack(anchor="w")

        ttk.Label(engine, text=_("Hardware")).grid(row=1, column=0, sticky="w", padx=8, pady=4)
        hardware_row = ttk.Frame(engine)
        hardware_row.grid(row=1, column=1, columnspan=3, sticky="w", padx=8, pady=4)
        ttk.Button(
            hardware_row, text=_("Re-detect hardware…"),
            command=self._open_hardware_wizard,
        ).pack(side="left", padx=(0, 8))
        help_icon(
            hardware_row,
            _("Checks for an NVIDIA GPU (CUDA), NPUs and DirectML and picks the "
            "fastest option. If an NVIDIA GPU can't be used yet it says why "
            "and can install the missing NVIDIA library."),
        ).pack(side="left")

        # Word-timing refinement — a plain on/off instead of the old
        # "none"/"stable_ts" dropdown; _save_and_close maps it back.
        ttk.Checkbutton(
            options,
            text=_("More exact word times (slower)"),
            variable=self._alignment_enabled,
        ).grid(row=5, column=0, columnspan=3, sticky="w", padx=8, pady=4)
        help_icon(
            options,
            _with_term(_("Refine word timings with stable-ts (slower)"), _("After transcribing, re-aligns every word's start/end time "
            "against the audio (stable-ts, about ±50 ms) for sharper "
            "per-word timing, e.g. karaoke highlighting in ASS/VTT "
            "subtitles. Adds roughly 10-30% to the run time, and needs a "
            "one-time ~700 MB component that is offered the first time "
            "you transcribe with this on.")),
        ).grid(row=5, column=3, sticky="w", padx=(0, 8), pady=4)
        ttk.Checkbutton(options, text=_("Limit GPU temperature"),
                        variable=self._gpu_temperature_enabled).grid(
            row=6, column=0, sticky="w", padx=8, pady=4)
        temperature_row = ttk.Frame(options)
        temperature_row.grid(row=6, column=1, columnspan=3, sticky="w", padx=8, pady=4)
        self._gpu_temperature_box = ttk.Spinbox(temperature_row, from_=60, to=90, width=5,
                                                textvariable=self._gpu_temperature_c)
        self._gpu_temperature_box.pack(side="left")
        ttk.Label(temperature_row, text=_("°C")).pack(side="left", padx=4)
        ttk.Label(temperature_row, text=_("NVIDIA only")).pack(side="left", padx=4)
        storage_row = ttk.Frame(options)
        storage_row.grid(row=7, column=0, columnspan=4, sticky="ew", padx=8, pady=4)
        ttk.Label(storage_row, text=_("Models, optional components and temporary media"),
                  wraplength=px(260)).pack(side="left")
        self._move_button = ttk.Button(storage_row, text=_("Move files…"), command=self._move_storage)
        self._move_button.pack(side="right")
        self._default_storage_button = ttk.Button(
            storage_row, text=_("Use default"), command=self._use_default_storage,
            state="normal" if self.app.app_config.get("storage_folder") else "disabled",
        )
        self._default_storage_button.pack(side="right", padx=4)
        ttk.Entry(storage_row, textvariable=self._storage_display, state="readonly",
                  width=18).pack(side="left", padx=6, fill="x", expand=True)
        from core import picture_reader

        if any(path.is_file() for path in picture_reader.model_files()):
            reader_row = ttk.Frame(options)
            reader_row.grid(row=8, column=0, columnspan=4, sticky="ew", padx=8, pady=4)
            ttk.Label(reader_row, text=_("Picture subtitles") + " · " + _("Models")).pack(side="left")
            ttk.Button(reader_row, text=_("Remove"),
                       command=lambda: self._remove_picture_models(reader_row)).pack(side="right")
        if self._selected_backend() not in _WHISPER_CATALOG_ENGINES:
            more.set_open(True)  # the engine in use, and what it still needs
        more.lift()  # last in the section, and in the Tab order
        return engine

    def _build_gemini_frame(self, body: ttk.Frame) -> ttk.LabelFrame:
        """Build the Gemini ("paste an API key") cloud engine's setup frame.

        Not packed here — _sync_engine_sections shows it only while this
        engine is picked.
        """
        cloud = section_labelframe(
            body, _("Cloud Speech-to-Text (Gemini)"),
            _("Optional — paste a free Gemini API key to transcribe via "
            "Google's cloud instead of this machine. Uploads your audio; "
            "see the privacy warning below before turning it on."),
        )
        ttk.Label(
            cloud,
            text=(
                _("PRIVACY: the Gemini engine UPLOADS your audio to Google for "
                "transcription. This BREAKS the offline guarantee — only use "
                "it for content you may send to a cloud service. The default "
                "engines stay fully offline.")
            ),
            foreground=tokens.themed(tokens.DANGER_TEXT),
            wraplength=px(680),
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 8))
        ttk.Label(cloud, text=_("Google API key")).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Entry(
            cloud, textvariable=self._cloud_api_key, show="*", width=52,
        ).grid(row=1, column=1, sticky="ew", padx=8, pady=4)
        ttk.Button(
            cloud, text=_("Test key"), command=self._test_cloud_key,
        ).grid(row=1, column=2, sticky="w", padx=8, pady=4)
        ttk.Label(
            cloud,
            textvariable=self._cloud_test_result,
            foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(680),
            justify="left",
        ).grid(row=2, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))
        ttk.Label(
            cloud,
            text=_("Get a free key at {site} (paste it above).", site="aistudio.google.com"),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).grid(row=3, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))
        ttk.Label(cloud, text=pgettext("model id field", "Model")).grid(
            row=4, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Entry(
            cloud, textvariable=self._cloud_model, width=32,
        ).grid(row=4, column=1, sticky="w", padx=8, pady=4)
        ttk.Label(
            cloud,
            text=_("Default: {model} (a current Gemini audio model).", model="gemini-3.5-flash"),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).grid(row=4, column=2, sticky="w", padx=8, pady=4)
        # No free-minutes figure here: the Gemini API's free tier is
        # rate-limited, not a monthly minute allowance (that 60 min/month
        # number is Google Cloud Speech-to-Text's, a different service).
        # A worker process records the minutes in config.json; the app's copy
        # in memory is from launch.
        sync_from_disk(self.app.app_config)
        used = float(self.app.app_config.get("cloud_stt_minutes_used") or 0.0)
        ttk.Label(
            cloud,
            text=_(
                "Cloud minutes used so far: {minutes} (counted on this "
                "computer). Real usage and any charges are only visible in "
                "Google's billing console:",
                minutes=f"{used:.1f}",
            ),
            wraplength=px(680),
            justify="left",
        ).grid(row=5, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        link = ttk.Label(
            cloud,
            text="https://console.cloud.google.com/billing",
            foreground=tokens.themed(tokens.LINK),
            cursor="hand2",
        )
        link.grid(row=6, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 4))
        link.bind("<Button-1>", lambda _e: self._open_billing_console())
        cloud.columnconfigure(1, weight=1)
        return cloud

    def _build_tinyasr_frame(self, body: ttk.Frame, *, kirinki: bool = False) -> ttk.LabelFrame:
        """The small model language: how often it is wrong, its files, and which one a start opens with."""
        from app.widgets.tabs import translated_choice_var

        tiny = ttk.LabelFrame(body, text=KIRINKI_LABEL if kirinki else "TinyASR · Telegram", padding=12)
        stored = self._kirinki_language if kirinki else self._tiny_language
        assert stored is not None
        labels = tinyasr_labels()
        if kirinki:
            labels = {code: name for code, name in labels.items() if code in KIRINKI_MODELS}
        row = ttk.Frame(tiny)
        ttk.Label(row, text=_("Language:")).pack(side="left")
        ttk.Combobox(row, textvariable=translated_choice_var(tiny, stored, labels), state="readonly",
                     values=list(labels.values()), width=24).pack(side="left", padx=8)
        row.pack(anchor="w", pady=(0, 6))
        offer = ttk.Label(tiny, text=tinyasr_offer(kirinki=kirinki), wraplength=560)
        source = ttk.Label(tiny, wraplength=560)
        for label in (offer, source):
            label.pack(anchor="w")

        def show(*_args: object) -> None:
            source.configure(text=kirinki_source(stored.get()) if kirinki else tinyasr_source(stored.get()))
            if _args:
                self._recheck_tinyasr(kirinki)

        show()
        stored.trace_add("write", show)
        ttk.Button(tiny, text=_("Download"), command=lambda: self._tinyasr_files(False, kirinki)).pack(side="left")
        ttk.Button(tiny, text=_("Remove"), command=lambda: self._tinyasr_files(True, kirinki)).pack(side="left", padx=8)
        return tiny

    def _recheck_tinyasr(self, kirinki: bool = False) -> None:
        """The files or the language changed: the last verdict on the engine no longer counts."""
        self._engine_deep_statuses.pop("kirinki" if kirinki else "tinyasr", None)
        self._probe_selected_engine()

    def _build_nvidia_frame(self, body: ttk.Frame) -> ttk.LabelFrame:
        """Build the NVIDIA Parakeet (local transformers) engine's setup frame.

        Not packed here — _sync_engine_sections shows it only while this
        engine is picked.
        """
        nvidia = section_labelframe(
            body, _("NVIDIA Parakeet (local, offline)"),
            _("An alternative offline speech engine (multilingual "
            "FastConformer/Parakeet) that runs entirely on this machine — "
            "no audio ever leaves the device. Downloads transformers + "
            "torch + the model (a few GB) automatically on first use."),
        )
        ttk.Label(
            nvidia,
            text=(
                _("Runs ENTIRELY on this machine (no audio leaves the device). "
                "On first use, transformers + torch and the model download "
                "automatically (a few GB, one time). The default is NVIDIA's "
                "multilingual Parakeet TDT v3; you can point this at any "
                "Hugging Face automatic-speech-recognition model id or a local "
                "folder. (NVIDIA's exact Nemotron-3.5 .nemo checkpoint needs "
                "the NeMo toolkit and is not loadable here.)")
            ),
            foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(680),
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 8))
        ttk.Label(nvidia, text=_("Model (HF id or local path)")).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        ttk.Entry(
            nvidia, textvariable=self._nvidia_model_id, width=52,
        ).grid(row=1, column=1, sticky="ew", padx=8, pady=4)
        ttk.Label(
            nvidia,
            text=_("Default: {model}", model="nvidia/parakeet-tdt-0.6b-v3"),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).grid(row=2, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))
        ttk.Button(
            nvidia, text=_("Prepare Parakeet model now..."),
            command=self._prepare_nvidia_asr_model,
        ).grid(row=3, column=0, sticky="w", padx=8, pady=(0, 8))
        ttk.Label(
            nvidia,
            text=(
                _("Installs transformers/torch/librosa and downloads the model "
                "ahead of time, instead of waiting on the first transcription.")
            ),
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(500), justify="left",
        ).grid(row=3, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 8))
        nvidia.columnconfigure(1, weight=1)
        return nvidia

    def _build_outputs_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Output formats": which transcript files every job writes."""
        outputs = section_labelframe(
            body, _("Output formats"),
            _("Which transcript file types to write for every transcription "
            "(SRT/VTT subtitles, plain TXT, JSON with timestamps, etc.). "
            "You can check more than one — all checked formats are "
            "written for every job."),
        )
        outputs.pack(fill="x", pady=(0, 14))
        ttk.Label(
            outputs, text=_("Transcripts are saved next to the file they come from."),
            wraplength=px(560), justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 6))
        offered = supported_formats()
        everyday = [name for name in _EVERYDAY_FORMATS if name in offered]
        others = [name for name in offered if name not in everyday]
        self._build_format_ticks(outputs, everyday, first_row=1)
        more = _more_options(outputs)
        more.grid(row=1 + len(everyday), column=0, columnspan=3, sticky="ew", padx=8, pady=(4, 6))
        self._build_format_ticks(more.body, others, first_row=0)
        # A format in use is not hidden.
        more.set_open(any(self._format_vars[name].get() for name in others))
        return outputs

    def _build_format_ticks(self, parent: tk.Misc, names: list[str], *, first_row: int) -> None:
        for i, name in enumerate(names):
            # Each checkbox + its hover-help icon share one cell frame so
            # the 3-per-row grid stays intact (a bare Checkbutton has no
            # spare column of its own to grid a second widget into).
            cell = ttk.Frame(parent)
            cell.grid(row=first_row + i // 3, column=i % 3, sticky="w", padx=8, pady=4)
            ttk.Checkbutton(
                cell,
                text=_format_label(name),
                variable=self._format_vars[name],
            ).pack(side="left")
            help_icon(
                cell, _format_help(name), wraplength=px(280),
            ).pack(side="left")

    def _build_noise_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Silence & noise": how the audio is prepared before the model
        hears it, plus hallucination flagging.

        These are exactly the settings "Apply noisy-audio preset" changes,
        so the preset button now sits in the same section as every value
        it sets — they used to be spread over the VAD, "Model & engine"
        and "AI Layer" sections.
        """
        noise = ttk.LabelFrame(body, text=_("Silence & noise")) if self._store else section_labelframe(
            body, _("Silence & noise"),
            _("How the audio is prepared before the model hears it: skip "
            "silent stretches (VAD), reduce background noise, or isolate "
            "vocals from music — plus flagging of lines that look "
            "hallucinated. 'Apply noisy-audio preset' at the bottom sets "
            "these for a typical non-studio recording."),
        )
        noise.pack(fill="x", pady=(0, 14))
        noise.columnconfigure(4, weight=1)  # the help signs stay beside their settings
        more = _more_options(noise)
        more.grid(row=6, column=0, columnspan=5, sticky="ew", padx=8, pady=(4, 6))
        options = more.body
        ttk.Checkbutton(
            options, text=_("Skip silent parts"),
            variable=self._vad_enabled,
            command=self._sync_vad_controls_state,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 2))
        help_icon(
            options,
            _with_term(_("Enable VAD (skip silent segments)"), _("On (recommended): silent stretches are detected and skipped "
            "before the audio reaches the speech model — faster, and it "
            "stops Whisper from hallucinating text into pure silence.\n\n"
            "Off: the whole file is sent to the model as-is, silence "
            "included. The three sliders right below only matter while "
            "this is on.\n\n"
            "Min silence: how long a gap must be to count as silence. "
            "Threshold: how confident the detector must be that audio is "
            "speech (lower = more sensitive). Speech pad: extra padding "
            "kept around each detected speech chunk.")),
        ).grid(row=0, column=3, sticky="w", padx=(0, 8), pady=(4, 2))
        self._vad_control_rows = [
            self._slider_row(options, _("Min silence (ms)"), self._vad_min_silence, 100, 2000, 50, 1),
            self._slider_row(options, _("Threshold"), self._vad_threshold, 0.1, 0.9, 0.05, 2, is_float=True),
            self._slider_row(options, _("Speech pad (ms)"), self._vad_speech_pad, 0, 1000, 50, 3),
        ]
        self._sync_vad_controls_state()

        ttk.Checkbutton(
            noise, text=_("Reduce background noise before transcribing"),
            variable=self._denoise_enabled,
            command=self._sync_denoise_level_state,
        ).grid(row=4, column=0, columnspan=2, sticky="w", padx=8, pady=(4, 2))
        help_icon(
            noise,
            _("Cleans hiss, hum and rumble out of the audio before the "
            "speech model hears it, which cuts hallucinated lines on "
            "noisy recordings.\n\n"
            "The audio is measured first: recordings that are already "
            "clean are left completely untouched, because over-cleaning "
            "makes transcripts worse, not better. The result is checked "
            "afterwards too — if the filter removed speech instead of "
            "noise, the original audio is used.\n\n"
            "Uses the bundled ffmpeg only: no download, no extra "
            "install, works offline. Costs roughly 20-40 seconds per "
            "hour of audio."),
        ).grid(row=4, column=3, sticky="w", padx=(0, 8), pady=(4, 2))
        self._denoise_level_label = ttk.Label(noise, text=_("Strength:"))
        self._denoise_level_label.grid(
            row=5, column=0, sticky="e", padx=(24, 4), pady=(0, 6)
        )
        self._denoise_level_combo = ttk.Combobox(
            noise, textvariable=self._denoise_level_display, state="readonly", width=12,
            values=[_denoise_level_labels()[v] for v in _DENOISE_LEVELS],
        )
        self._denoise_level_combo.grid(
            row=5, column=1, sticky="w", padx=4, pady=(0, 6)
        )
        self._denoise_level_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_denoise_level_selected()
        )
        help_icon(
            noise,
            _("Auto (recommended) measures each recording and picks the "
            "gentlest setting that helps — including doing nothing at "
            "all. Pick a fixed strength only to override that "
            "measurement on material you know well; a fixed strength is "
            "applied even to clean audio."),
        ).grid(row=5, column=3, sticky="w", padx=(0, 8), pady=(0, 6))
        self._sync_denoise_level_state()

        if not self._store:
            ttk.Checkbutton(
                options, text=_("Separate voices from music first (slow)"),
                variable=self._demucs_enabled,
            ).grid(row=6, column=0, columnspan=3, sticky="w", padx=8, pady=4)
            help_icon(
                options,
                _("Separates the voice from background music before transcribing. "
                "Helps when loud music covers the speech; leave it off for clear "
                "recordings. The first use downloads a small model (30 MB)."),
            ).grid(row=6, column=3, sticky="w", padx=(0, 8), pady=4)

        # Hallucination detector toggle (v0.8).
        ttk.Checkbutton(
            options,
            text=_("Flag doubtful lines"),
            variable=self._hallucination_detect,
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=8, pady=4)
        help_icon(
            options,
            _with_term(_("Flag likely hallucinations (repetition + BoH heuristics)"), _("Marks segments that look like Whisper's known failure modes "
            "on silence/noise: repeated phrases, or text matching common "
            "'beginning of hallucination' (BoH) patterns. Flags them in "
            "the output rather than removing them.")),
        ).grid(row=7, column=3, sticky="w", padx=(0, 8), pady=4)

        ttk.Button(
            options, text=_("Apply noisy-audio preset"),
            command=self._apply_noisy_audio_preset,
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 10))
        if self._store:
            return noise
        help_icon(
            options,
            _("One click for a non-studio recording (street noise, a "
            "crowded room, a phone call): turns on VAD + denoise "
            "(fixed 'medium', not 'auto') + hallucination flagging, and "
            "raises the VAD threshold so background noise is less "
            "likely to be misread as speech. Does not separate voices "
            "from music: turn that on above if music covers the speech."),
        ).grid(row=8, column=3, sticky="w", padx=(0, 8), pady=(8, 10))
        more.lift()  # last in the section, and in the Tab order
        return noise

    def _build_prompt_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Prompt & hotwords": user-authored text that steers recognition."""
        prompt_section = _expert_section(
            body, _("Names and unusual words"),
            _with_term(_("Prompt & hotwords"), _("Optional text fed to the model before it starts, and words "
            "to bias recognition toward.")),
        )
        prompt_section.pack(fill="x", pady=(0, 14))

        ttk.Label(prompt_section, text=_("What it is about (helps with spelling)")).grid(row=0, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(prompt_section, textvariable=self._initial_prompt, width=42).grid(
            row=0, column=1, sticky="ew", padx=8, pady=4
        )
        help_icon(
            prompt_section,
            _with_term(_("Initial prompt"), _("Optional text fed to the model as context before it starts — "
            "e.g. proper nouns or a punctuation/formatting style to "
            "nudge it toward. Leave blank for none.")),
        ).grid(row=0, column=2, sticky="w", padx=8, pady=4)
        ttk.Label(prompt_section, text=_("Names and unusual words")).grid(row=1, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(prompt_section, textvariable=self._hotwords, width=42).grid(
            row=1, column=1, sticky="ew", padx=8, pady=4
        )
        help_icon(
            prompt_section,
            _with_term(_("Hotwords (comma-separated)"), _("Words or short phrases (names, jargon, acronyms) the model "
            "should be biased toward recognizing correctly when it hears "
            "something close to them.")),
        ).grid(row=1, column=2, sticky="w", padx=8, pady=4)
        ttk.Label(prompt_section, text=_("Corrections (wrong = right)")).grid(
            row=2, column=0, sticky="nw", padx=8, pady=4)
        rules = ttk.Frame(prompt_section)
        rules.grid(row=2, column=1, sticky="ew", padx=8, pady=4)
        field = self._corrections = tk.Text(
            rules, width=42, height=4, wrap="none", undo=True, font="TkTextFont")
        scroll = ttk.Scrollbar(rules, orient="vertical", command=field.yview)
        field.configure(yscrollcommand=scroll.set)
        field.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        rules.columnconfigure(0, weight=1)
        saved = self.app.app_config.get("corrections")
        field.insert("1.0", saved if isinstance(saved, str) else "")
        field.edit_reset()
        self._corrections_shown = field.get("1.0", "end-1c")
        field.bind("<Tab>", lambda e: self._leave_text(e.widget.tk_focusNext()))
        field.bind("<Shift-Tab>", lambda e: self._leave_text(e.widget.tk_focusPrev()))
        help_icon(prompt_section, self._corrections_help()).grid(
            row=2, column=2, sticky="nw", padx=8, pady=4)
        note = self._hint_note = ttk.Label(
            prompt_section, wraplength=px(360), **rtl_layout.text_kw(prompt_section, justify="left"))
        note.grid(row=3, column=0, columnspan=3, sticky="ew", padx=8, pady=4)

        def refresh(*_args: str) -> None:
            message = _hint_warning(engine_value_for_label(self._backend_display.get()),
                                    self._initial_prompt.get(), self._hotwords.get())
            note.configure(text=message)
            if message:
                note.grid()
            else:
                note.grid_remove()

        traces = [(var, var.trace_add("write", refresh))
                  for var in (self._backend_display, self._initial_prompt, self._hotwords)]

        def detach(_event: object) -> None:
            for var, token in traces:
                var.trace_remove("write", token)

        note.bind("<Destroy>", detach, add="+")
        refresh()
        prompt_section.columnconfigure(1, weight=1)
        return prompt_section

    @staticmethod
    def _corrections_help() -> str:
        return _("One correction per line: wrong = right. Every new transcript is corrected before "
                 "it is saved. Only whole words change, and capital letters count.")

    def _leave_text(self, target: "tk.Misc | None") -> str:
        """Tab moves on from a multi-line field instead of typing a tab into it."""
        self._set_pointer_used(False)  # the "break" keeps this key from the window
        if target is not None:
            target.focus_set()
        return "break"

    def _edited_corrections(self) -> str | None:
        """The corrections list if it was changed here; another window may add to it meanwhile."""
        if self._corrections is None:
            return None
        text = self._corrections.get("1.0", "end-1c")
        return None if text == self._corrections_shown else text.strip()

    def _unusable_corrections(self) -> bool:
        """Tell the user about lines that hold no correction, before anything is saved."""
        refused = parse_corrections(self._edited_corrections()).refused
        if refused and self._corrections is not None:
            from tkinter import messagebox
            shown = [*refused[:5], *(["…"] if len(refused) > 5 else [])]
            messagebox.showwarning(_("Corrections (wrong = right)"),
                                   "\n".join(shown) + "\n\n" + self._corrections_help(), parent=self)
            self._show(self._corrections)
            self._corrections.focus_set()
        return bool(refused)

    def _build_ai_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"AI Layer": the optional LLM behind the transcript viewer's AI
        Tools tab and the auto-chapter titles."""
        ai = _expert_section(
            body, _("AI Tools"),
            _with_term(_("AI Layer (optional)"), _("Optional AI extras on top of the transcript: the transcript "
            "viewer's AI Tools (summaries, action items, Q&A, translation) "
            "and sentence-like auto-chapter titles — run by a small model "
            "on this machine (Local) or by your own API (Remote).")),
        )
        ai.pack(fill="x", pady=(0, 14))
        ttk.Checkbutton(
            ai, text=_("Enable AI tools (summaries, Q&A, translation, chapter titles)"),
            variable=self._ai_enabled,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=4)
        help_icon(
            ai,
            _("Master switch for the transcript viewer's AI Tools tab "
            "(summarize, action items, ask, translate) and for "
            "sentence-like auto-chapter titles (without it, chapters get "
            "plain generic titles). 'LLM provider' below picks where the "
            "model runs."),
        ).grid(row=0, column=3, sticky="w", padx=(0, 8), pady=4)

        ttk.Label(ai, text=_("Where the AI runs")).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        provider_combo = ttk.Combobox(
            ai, textvariable=self._llm_provider_display, state="readonly",
            values=_llm_provider_labels(), width=40,
        )
        provider_combo.grid(row=1, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        provider_combo.bind(
            "<<ComboboxSelected>>", lambda _e: self._sync_llm_provider_rows()
        )
        help_icon(
            ai,
            _with_term(_("LLM provider"), _("Local (default): a small offline model on "
            "this machine — nothing leaves it. Install it once with "
            "'Install AI model…'.\n\n"
            "Remote: sends the same summarise/action-items/ask/translate "
            "requests to an OpenAI-compatible '/chat/completions' "
            "endpoint you configure instead — the real OpenAI API "
            "with your own key, or a self-hosted server (Ollama, LM "
            "Studio, vLLM) or proxy (OpenRouter) if you point the Base "
            "URL at one. Your transcript text is sent to whatever "
            "endpoint you configure — only use this with a provider you "
            "trust.")),
        ).grid(row=1, column=3, sticky="w", padx=(0, 8), pady=4)

        # Local provider only (see _sync_llm_provider_rows).
        install_btn = ttk.Button(
            ai, text=_("Install AI model…"),
            command=self._install_ai_model,
        )
        install_btn.grid(row=2, column=0, sticky="w", padx=8, pady=4)
        self._install_ai_note = tk.StringVar(value=self._ai_model_note())
        install_note = ttk.Label(
            ai,
            textvariable=self._install_ai_note,
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(360), justify="left",
        )
        install_note.grid(row=2, column=1, columnspan=2, sticky="w", padx=8, pady=4)
        self._llm_local_widgets: list[tk.Widget] = [install_btn, install_note]

        # Remote provider only.
        url_label = ttk.Label(ai, text=_("Base URL"))
        url_label.grid(row=3, column=0, sticky="w", padx=8, pady=4)
        url_entry = ttk.Entry(ai, textvariable=self._llm_remote_base_url, width=42)
        url_entry.grid(row=3, column=1, columnspan=2, sticky="ew", padx=8, pady=4)
        groq_btn = ttk.Button(ai, text=_("Use Groq"), command=self._use_groq_preset)
        groq_btn.grid(row=3, column=3, sticky="w", padx=(0, 8), pady=4)
        key_label = ttk.Label(ai, text=_("API key"))
        key_label.grid(row=4, column=0, sticky="w", padx=8, pady=4)
        key_entry = ttk.Entry(
            ai, textvariable=self._llm_remote_api_key, show="*", width=42,
        )
        key_entry.grid(row=4, column=1, columnspan=2, sticky="ew", padx=8, pady=4)
        key_hint = ttk.Label(
            ai, text=_("Get a key at {site} (OpenAI) or a free one at {groq}. "
                       "Leave blank for a local server that doesn't need one.",
                       site="platform.openai.com", groq="console.groq.com"),
            foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(420), justify="left",
        )
        key_hint.grid(row=5, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))
        model_label = ttk.Label(ai, text=pgettext("model id field", "Model"))
        model_label.grid(row=6, column=0, sticky="w", padx=8, pady=4)
        model_entry = ttk.Entry(ai, textvariable=self._llm_remote_model, width=42)
        model_entry.grid(row=6, column=1, columnspan=2, sticky="ew", padx=8, pady=4)
        model_help = help_icon(
            ai,
            _("The exact model id your endpoint expects, e.g. gpt-4o-mini "
            "for OpenAI, openai/gpt-oss-120b for Groq, or a "
            "locally-loaded model's name for Ollama/LM Studio. "
            "Different accounts/servers have different models available."),
        )
        model_help.grid(row=6, column=3, sticky="w", padx=(0, 8), pady=4)
        self._llm_remote_widgets: list[tk.Widget] = [
            url_label, url_entry, groq_btn, key_label, key_entry, key_hint,
            model_label, model_entry, model_help,
        ]

        ttk.Checkbutton(
            ai, text=_("Make chapters automatically"),
            variable=self._auto_chapters_enabled,
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=8, pady=(10, 4))
        help_icon(
            ai,
            _with_term(_("Generate auto-chapter markers (writes <name>.chapters.json)"), _("Splits the transcript into chapters at natural long pauses "
            "and writes them to a separate <name>.chapters.json file next "
            "to the transcript. Titles are a short generic label by "
            "default, or a real sentence-like title when 'Enable AI "
            "tools' above is also on. Browse them from the transcript "
            "viewer's Chapters tab.")),
        ).grid(row=7, column=3, sticky="w", padx=(0, 8), pady=(10, 4))
        ai.columnconfigure(1, weight=1)
        self._sync_llm_provider_rows()
        return ai

    def _build_watch_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Watched folder": auto-queue new files dropped into a folder."""
        watch = section_labelframe(
            body, _("Watched folder"),
            _("Automatically queues any new audio/video file dropped into "
            "this folder for transcription, using your current Transcribe "
            "settings — no need to open the app and browse for it."),
        )
        watch.pack(fill="x", pady=(0, 14))
        ttk.Checkbutton(
            watch, text=_("Auto-transcribe new files dropped here"),
            variable=self._watched_folder_enabled,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=4)
        ttk.Label(watch, text=_("Folder")).grid(row=1, column=0, sticky="w", padx=8, pady=4)
        ttk.Entry(watch, textvariable=self._watched_folder, width=42).grid(
            row=1, column=1, sticky="ew", padx=8, pady=4
        )
        ttk.Button(
            watch, text=_("Browse..."),
            command=self._browse_watched_folder,
        ).grid(row=1, column=2, sticky="w", padx=8, pady=4)
        watch.columnconfigure(1, weight=1)
        return watch

    def _build_download_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"Downloads (yt-dlp)": SponsorBlock cuts, browser cookies, updates.

        "Transcribe after download" is deliberately not repeated here —
        the Download tab has its own checkbox for it, right next to
        the download it applies to.
        """
        download = _expert_section(
            body, _("Downloads"),
            _with_term(_("Downloads (yt-dlp)"), _("Options for video downloads (Download tab): which "
            "SponsorBlock segments get cut, browser cookies for "
            "login-walled sites, and how the video downloader stays up "
            "to date.")),
        )
        download.pack(fill="x", pady=(0, 14))
        cut_head = ttk.Frame(download)
        cut_head.grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 4))
        ttk.Label(cut_head, text=_("Cut out of downloaded videos:")).pack(side="left")
        help_icon(
            cut_head,
            _with_term(_("SponsorBlock — remove these segments:"), _("SponsorBlock is a community-maintained database of "
            "skippable segments (ads, intros, self-promo, etc.) for the "
            "exact video. Checked categories are cut from the downloaded "
            "file automatically when the site has data for it.")),
        ).pack(side="left", padx=(4, 0))
        for i, (cat, label) in enumerate(_SPONSORBLOCK_CATEGORIES):
            ttk.Checkbutton(download, text=translate(label), variable=self._sb_vars[cat]).grid(
                row=1 + i // 3, column=i % 3, sticky="w", padx=8, pady=2
            )
        ttk.Label(
            download,
            text=(_("Cookies from browser (for login-walled sites — Facebook /"
                  " Instagram / TikTok stories, some YouTube Shorts):")),
            wraplength=px(560), justify="left",
        ).grid(row=4, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2))
        ttk.Combobox(
            download, textvariable=self._cookies_browser, state="readonly",
            width=14,
            values=cookie_browser_choices(
                str(self.app.app_config.get("cookies_from_browser") or "")
            ),
        ).grid(row=5, column=0, sticky="w", padx=8, pady=(0, 4))
        self._build_yt_dlp_update_choice(download, row=6)
        self._build_caption_choice(download, row=12)
        return download

    def _build_caption_choice(self, parent: ttk.LabelFrame, *, row: int) -> None:
        """What a download to transcribe does when the video already has subtitles."""
        ttk.Label(
            parent,
            text=_("When a video already has subtitles and I download it to transcribe:"),
        ).grid(row=row, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2))
        choices = (
            (_("Ask me each time"), "ask"),
            (_("Use the subtitles (seconds) instead of transcribing"), "captions"),
            (_("Always download and transcribe"), "transcribe"),
        )
        for i, (text, value) in enumerate(choices, start=1):
            ttk.Radiobutton(
                parent, text=text, value=value, variable=self._caption_choice_var,
            ).grid(row=row + i, column=0, columnspan=3, sticky="w", padx=24, pady=1)

    def _build_yt_dlp_update_choice(self, parent: ttk.LabelFrame, *, row: int) -> None:
        """Video downloader updates: ask (default) / automatic / never. Local only."""
        from core import yt_dlp_update as _ytu

        ttk.Label(parent, text=_("Video downloader updates:")).grid(
            row=row, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 2)
        )
        choices = (
            (_("Ask me when a failed download suggests it is out of date"), _ytu.MODE_ASK),
            (_("Keep it up to date automatically (checks at most once a day, before a download)"),
             _ytu.MODE_AUTO),
            (_("Never update it"), _ytu.MODE_NEVER),
        )
        for i, (text, value) in enumerate(choices, start=1):
            ttk.Radiobutton(
                parent, text=text, value=value, variable=self._yt_dlp_update_mode,
            ).grid(row=row + i, column=0, columnspan=3, sticky="w", padx=24, pady=1)
        if _ytu.can_self_update():
            note = _(
                "Updates come from yt-dlp's own GitHub releases (stable), are "
                "checked against their published checksums and go to a copy "
                "in your user folder; the app's own copy is never changed."
            )
        else:
            note = _(
                "This copy of the app cannot update its video downloader by "
                "itself; a new app version brings a newer one."
            )
        ttk.Label(
            parent, text=note, wraplength=px(560), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
        ).grid(row=row + len(choices) + 1, column=0, columnspan=3, sticky="w", padx=24, pady=(0, 6))

    def _build_misc_section(self, body: ttk.Frame) -> ttk.LabelFrame:
        """"App behaviour": tray, usage statistics, Work offline, update notice."""
        misc = ttk.LabelFrame(body, text=_("App behaviour")) if self._store else section_labelframe(
            body, _("App behaviour"),
            _("General app behaviour: whether closing the window minimises "
            "to the system tray instead of exiting, whether usage "
            "statistics (no audio or transcript content) are sent, whether "
            "the app works offline, and whether it tells you about a new "
            "version."),
        )
        misc.pack(fill="x", pady=(0, 14))
        self._build_ui_language_choice(misc)
        self._build_theme_choice(misc)
        tray_row = ttk.Frame(misc)
        tray_row.pack(anchor="w", padx=8)
        tray_check = ttk.Checkbutton(
            tray_row, text=_("Minimise to system tray instead of exit"),
            variable=self._minimise_to_tray,
        )
        tray_check.pack(side="left", padx=(0, 8), pady=4)
        help_icon(
            tray_row,
            _("When on, closing the main window (the X button) hides it to "
            "a small icon near the clock instead of quitting — any "
            "running or queued jobs keep going in the background. Click "
            "the tray icon to bring the window back, or use its right-"
            "click menu to Exit for real."),
        ).pack(side="left")
        # Where the tray cannot work (macOS, pystray / Pillow missing, a desktop without one)
        # the checkbox is disabled and says why, instead of offering a
        # switch that would silently do nothing.
        tray_reason = tray.unavailable_reason() or tray.desktop_reason(self.app)
        self._tray_supported = not tray_reason
        if tray_reason:
            tray_check.state(["disabled"])
            ttk.Label(
                tray_row, text=tray_reason,
                foreground=tokens.themed(tokens.TEXT_MUTED),
            ).pack(side="left", padx=(8, 0))
        ttk.Checkbutton(
            misc, text=_("Keep the computer awake"),
            variable=self._prevent_idle_sleep,
        ).pack(anchor="w", padx=8, pady=(4, 0))
        ttk.Label(
            misc, text=_("For new recordings, transcriptions and downloads. "
                         "The screen can turn off. The system may ignore this request."),
            wraplength=px(520), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
        ).pack(anchor="w", padx=28, pady=(0, 4))
        offline_row = ttk.Frame(misc)
        offline_row.pack(anchor="w", padx=8)
        ttk.Checkbutton(
            offline_row, text=_("Work offline (also in the File menu)"),
            variable=self._work_offline,
        ).pack(side="left", padx=(0, 8), pady=4)
        if self._store:
            self._build_statistics_choice(misc)
            return misc
        help_icon(
            offline_row,
            _("When on, the app makes no network connection at all: no update "
            "check, no usage statistics, no online settings. Local "
            "transcription works with the models already on this computer. "
            "Anything that needs the internet (a link, a model download, a "
            "cloud engine) tells you so and offers to turn this off."),
        ).pack(side="left")
        self._build_updates_choice(misc)
        self._build_statistics_choice(misc)
        more = _more_options(misc)
        more.pack(fill="x", padx=8, pady=(4, 6))
        tts_row = ttk.Frame(more.body)
        tts_row.pack(anchor="w", fill="x")
        ttk.Checkbutton(
            tts_row, text=_("Text to Voice: no text length limit (advanced)"),
            variable=self._tts_no_text_limit,
        ).pack(side="left", padx=8, pady=4)
        help_icon(
            tts_row,
            ngettext(
                "Off by default: one Text to Voice job takes up to "
                "{count} character (about 90 minutes of "
                "speech). When on, longer texts are accepted. A long job is still "
                "spoken piece by piece, so it can be cancelled and continued, and "
                "the time, file size and free disk space are still checked before "
                "it starts. A very long text can take many hours.",
                "Off by default: one Text to Voice job takes up to "
                "{count} characters (about 90 minutes of "
                "speech). When on, longer texts are accepted. A long job is still "
                "spoken piece by piece, so it can be cancelled and continued, and "
                "the time, file size and free disk space are still checked before "
                "it starts. A very long text can take many hours.",
                tts_plan.MAX_TEXT_CHARS,
                count=f"{tts_plan.MAX_TEXT_CHARS:,}",
            ),
        ).pack(side="left")
        if subtitle_edit.is_supported():
            self._build_subtitle_edit_row(more.body)
        self._build_finish_hooks_rows(more.body)
        return misc

    def _build_statistics_choice(self, misc: ttk.LabelFrame) -> None:
        ttk.Checkbutton(
            misc,
            text=_("Usage statistics"),
            variable=self._telemetry_opt_in,
        ).pack(anchor="w", padx=8, pady=4)
        if self._store:
            ttk.Label(
                misc,
                text=_("- Optional usage statistics: sends run details and an install ID, without file names or audio."),
                wraplength=px(520), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
            ).pack(anchor="w", padx=28, pady=(0, 4))

    def _build_theme_choice(self, parent: ttk.LabelFrame) -> None:
        """Light, dark or as the system: the same three as in the View menu."""
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", padx=8, pady=4)
        ttk.Label(row, text=_("Theme:")).pack(side="left")
        for label, value in ((pgettext("theme", "Light"), "light"),
                             (pgettext("theme", "Dark"), "dark"),
                             (pgettext("theme", "System"), "system")):
            ttk.Radiobutton(row, text=label, value=value, variable=self._theme).pack(
                side="left", padx=(8, 0))

    def _build_ui_language_choice(self, parent: ttk.LabelFrame) -> None:
        """The interface language: "Automatic" or one of the shipped catalogs, by its own name."""
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", padx=8, pady=(8, 4))
        self._language_label = ttk.Label(row, text=_("Interface language:"))
        self._language_label.pack(side="left")
        combo = ttk.Combobox(
            row, textvariable=self._ui_language_display, state="readonly", width=40,
            values=[label for label, _value in self._ui_language_choices],
        )
        combo.pack(side="left", padx=(6, 4))
        self._ui_language_combo = combo
        help_icon(
            row,
            _("The language of the app's menus, buttons and messages. Automatic uses the "
              "language of your system when a translation for it is available, "
              "otherwise English. A change applies the next time you start the app."),
        ).pack(side="left")
        self._set_ui_language_fonts()
        combo.bind("<<ComboboxSelected>>", lambda _e: self._set_ui_language_fonts(), add="+")

    def _set_ui_language_fonts(self) -> None:
        """Windows: fonts with glyphs for every language name (see ``_ui_language_family``).

        The box gets the font of the name it shows; the drop-down list, one font for all names,
        gets Segoe UI, whose fallback draws the other scripts at the right height
        (``app.theme.script_fonts``). Elsewhere the platform's fonts stay.
        """
        combo = getattr(self, "_ui_language_combo", None)
        if combo is None or not sys.platform.startswith("win"):
            return
        size = getattr(self, "_ui_language_font_size", None)
        if size is None:
            try:
                name = str(combo.cget("font") or "") or "TkTextFont"
                size = int(tkfont.nametofont(name, root=combo).cget("size"))
            except (tk.TclError, ValueError):
                size = tokens.FONT_BODY
            self._ui_language_font_size = size
        installed = script_fonts.installed_families(combo)
        value = self._ui_language_value(self._ui_language_display.get())
        known = i18n.LANGUAGES_BY_CODE.get(value or "")
        family = _ui_language_family(value or "", known.endonym if known else combo.get(), installed)
        if family is not None:
            combo.configure(font=(family, size))
        ui = tokens.FONT_FAMILIES_WINDOWS["ui"]
        if ui not in installed:
            return
        try:
            popdown = str(combo.tk.call("ttk::combobox::PopdownWindow", str(combo)))
            combo.tk.call(f"{popdown}.f.l", "configure", "-font", (ui, size))
        except tk.TclError as e:
            logger.info("Could not set the font of the interface-language list: %s", e)

    def _ui_language_value(self, label: str) -> str | None:
        """The stored ``ui_language`` value of a picker label, or None for an unknown label."""
        for shown, value in self._ui_language_choices:
            if shown == label:
                return value
        return None

    def _build_subtitle_edit_row(self, parent: ttk.Frame) -> None:
        """Windows only: where SubtitleEdit.exe is, for a portable copy."""
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", padx=8, pady=4)
        ttk.Label(row, text=_("Subtitle Edit program:")).pack(side="left")
        ttk.Entry(row, textvariable=self._subtitle_edit_path, width=36).pack(
            side="left", padx=(6, 4)
        )
        ttk.Button(row, text=_("Browse…"), command=self._browse_subtitle_edit).pack(side="left")
        help_icon(
            row,
            _("Leave empty to use an installed Subtitle Edit (found automatically). "
            "Choose SubtitleEdit.exe here only for a portable copy. The "
            "\"Open in Subtitle Edit\" button after a job uses it."),
        ).pack(side="left", padx=(4, 0))

    def _build_finish_hooks_rows(self, parent: ttk.Frame) -> None:
        """After a job: copy the transcript to an Obsidian folder, notify a web address."""
        row = ttk.Frame(parent)
        row.pack(anchor="w", fill="x", padx=8, pady=4)
        ttk.Label(row, text=_("Copy the transcript to an Obsidian vault folder:")).pack(side="left")
        ttk.Entry(row, textvariable=self._obsidian_vault_dir, width=30).pack(
            side="left", padx=(6, 4)
        )
        ttk.Button(row, text=_("Browse…"), command=self._browse_obsidian_vault).pack(side="left")
        help_icon(
            row,
            _("Leave empty to turn off. Each finished job adds a Markdown note here; "
              "existing notes are never replaced."),
        ).pack(side="left", padx=(4, 0))
        hook = ttk.Frame(parent)
        hook.pack(anchor="w", fill="x", padx=8, pady=4)
        ttk.Label(hook, text=_("Notify a web address when a job finishes:")).pack(side="left")
        ttk.Entry(hook, textvariable=self._finish_webhook_url, width=30).pack(
            side="left", padx=(6, 4)
        )
        help_icon(
            hook,
            _("Leave empty to turn off. Sends the job's name, language, length and saved "
              "files when it finishes. https only (or http on this computer); "
              "Work offline stops it."),
        ).pack(side="left", padx=(4, 0))
        secret = ttk.Frame(parent)
        secret.pack(anchor="w", fill="x", padx=24, pady=(0, 4))
        ttk.Label(secret, text=_("Secret (optional):")).pack(side="left")
        ttk.Entry(secret, textvariable=self._finish_webhook_secret, show="*", width=24).pack(
            side="left", padx=(6, 12)
        )
        ttk.Checkbutton(
            secret, text=_("Also send the transcript text"),
            variable=self._finish_webhook_include_text,
        ).pack(side="left")

    def _browse_obsidian_vault(self) -> None:
        from tkinter import filedialog
        folder = filedialog.askdirectory(
            parent=self, title=_("Choose your Obsidian vault folder"))
        if folder:
            self._obsidian_vault_dir.set(folder)

    def _browse_subtitle_edit(self) -> None:
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self,
            title=_("Choose SubtitleEdit.exe"),
            filetypes=[(_("Program"), "*.exe"), (_("All files"), "*.*")],
        )
        if path:
            self._subtitle_edit_path.set(path)

    def _build_updates_choice(self, parent: ttk.LabelFrame) -> None:
        """New versions: notify (default) or off. Never set by the online config."""
        from core import updates as _updates

        ttk.Label(parent, text=_("New versions:")).pack(anchor="w", padx=8, pady=(8, 0))
        for text, value in (
            (_("Tell me when a new version is available (a quiet bar under the menu)"), True),
            (_("Don't check for updates"), False),
        ):
            ttk.Radiobutton(
                parent, text=text, value=value, variable=self._update_check_enabled,
            ).pack(anchor="w", padx=24, pady=1)
        if _updates.disabled_by_environment():
            note = _(
                "The {variable} environment variable turns the daily check off on "
                "this computer. Help → Check for updates… always works. The app "
                "never installs anything by itself.",
                variable=_updates.DISABLE_ENV_VAR,
            )
        else:
            note = _(
                "Help → Check for updates… always works. The app never installs "
                "anything by itself."
            )
        ttk.Label(
            parent, text=note, wraplength=px(560), justify="left", foreground=tokens.themed(tokens.TEXT_MUTED),
        ).pack(anchor="w", padx=24, pady=(0, 6))

    def _build_gcloud_frame(self, body) -> ttk.LabelFrame:
        """Build the Google Cloud Speech-to-Text (service-account) frame.

        Kept separate from the Gemini "paste a key" frame because the two
        cloud paths authenticate differently (an API key vs. a downloaded
        service-account JSON file) and a non-technical user must not
        confuse them. Not packed here — _sync_engine_sections shows it
        only while this engine is picked.
        """
        gc = section_labelframe(
            body, _("Google Cloud Speech-to-Text (service account)"),
            _("Optional — the full Google Cloud Speech-to-Text service, "
            "signed in with a downloaded service-account JSON file (not "
            "the simple API key the separate Gemini engine uses). The "
            "only engine in this app that natively combines real "
            "word-level timestamps, speaker diarization, AND a cheap "
            "Batch mode for long files (~$0.004/minute, usually ready "
            "within 24 hours). New accounts get 60 free minutes/month "
            "plus a $300/90-day credit. Uploads your audio to Google — "
            "not offline."),
        )

        ttk.Label(
            gc,
            text=(
                _("This is the FULL Google Cloud Speech-to-Text service. It "
                "signs in with a service-account JSON file you download from "
                "the Google Cloud console (NOT the simple API key the "
                "separate Gemini engine uses). New Google Cloud customers get "
                "60 free minutes every month plus a $300 / 90-day credit.\n\n"
                "It is the only engine here that combines all three: real "
                "word-level timestamps, speaker diarization, and a cheap "
                "Batch mode for long files — Batch costs about "
                "$0.004/minute (~75% less than Standard's ~$0.016/minute) "
                "and is usually ready within 24 hours.")
            ),
            wraplength=px(680),
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 8))

        # -- service-account JSON file row --------------------------------
        ttk.Label(gc, text=_("Service-account JSON file:")).grid(
            row=1, column=0, sticky="w", padx=8, pady=4
        )
        self._gcloud_path_label = ttk.Label(
            gc,
            text=self._gcloud_path_display(),
            foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(560),
            justify="left",
        )
        self._gcloud_path_label.grid(row=1, column=1, sticky="ew", padx=8, pady=4)
        ttk.Button(
            gc, text=_("Browse..."), command=self._browse_gcloud_credentials,
        ).grid(row=1, column=2, sticky="w", padx=8, pady=4)

        btns = ttk.Frame(gc)
        btns.grid(row=2, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))
        ttk.Button(
            btns, text=_("How do I get this file?"),
            command=self._show_gcloud_help,
        ).pack(side="left")
        ttk.Button(
            btns, text=_("Test connection"),
            command=self._test_gcloud_connection,
        ).pack(side="left", padx=(8, 0))
        ttk.Label(
            gc,
            textvariable=self._gcloud_test_result,
            foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(680),
            justify="left",
        ).grid(row=3, column=1, columnspan=2, sticky="w", padx=8, pady=(0, 4))

        # -- batch mode + bucket ------------------------------------------
        ttk.Checkbutton(
            gc,
            text=_("Batch mode (cheaper, slower)"),
            variable=self._gcloud_batch_mode,
            command=self._refresh_gcloud_dynamic,
        ).grid(row=4, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        ttk.Label(
            gc,
            text=(
                _("Batch is ~75% cheaper (~$0.004/min vs ~$0.016/min) but can "
                "take up to ~24 hours and needs a Google Cloud Storage bucket "
                "you own.")
            ),
            foreground=tokens.themed(tokens.TEXT_MUTED),
            wraplength=px(680),
            justify="left",
        ).grid(row=5, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 4))
        ttk.Label(gc, text=_("Cloud Storage bucket:")).grid(
            row=6, column=0, sticky="w", padx=8, pady=4
        )
        self._gcloud_bucket_entry = ttk.Entry(
            gc, textvariable=self._gcloud_bucket, width=42,
        )
        self._gcloud_bucket_entry.grid(row=6, column=1, sticky="ew", padx=8, pady=4)
        help_icon(
            gc,
            _("Only needed for Batch mode above: the name of a Google Cloud "
            "Storage bucket YOU own, that this Google Cloud account has "
            "access to. Create one in the Cloud Storage section of the "
            "console if you don't have one yet."),
        ).grid(row=6, column=2, sticky="w", padx=(0, 8), pady=4)

        # -- diarization ---------------------------------------------------
        ttk.Checkbutton(
            gc,
            text=_("Identify speakers"),
            variable=self._gcloud_diarization,
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=8, pady=4)
        help_icon(
            gc,
            _with_term(_("Detect speakers (diarization)"), _("Labels which speaker said each part of the transcript "
            "(Speaker 1, Speaker 2, ...). Works in both modes above. In "
            "Batch mode, labels stay consistent across the whole file. In "
            "Standard (online) mode, audio is sent to Google in ~1-minute "
            "pieces and the speaker numbering restarts each time, so the "
            "same person can end up under a different label in different "
            "parts of the transcript.")),
        ).grid(row=7, column=3, sticky="w", padx=(0, 8), pady=4)

        # -- live usage / cost estimate -----------------------------------
        ttk.Label(
            gc,
            textvariable=self._gcloud_usage_text,
            wraplength=px(680),
            justify="left",
        ).grid(row=8, column=0, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        ttk.Label(
            gc,
            text=_("(local estimate — see Google Cloud Console for the real figure)"),
            foreground=tokens.themed(tokens.TEXT_MUTED),
        ).grid(row=9, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 2))
        usage_link = ttk.Label(
            gc,
            text=_("Open billing/usage console"),
            foreground=tokens.themed(tokens.LINK),
            cursor="hand2",
        )
        usage_link.grid(row=10, column=0, columnspan=3, sticky="w", padx=8, pady=(0, 4))
        usage_link.bind(
            "<Button-1>", lambda _e: self._open_url(_GCLOUD_USAGE_CONSOLE)
        )

        # -- privacy note --------------------------------------------------
        ttk.Label(
            gc,
            text=_("Cloud transcription uploads your audio to Google (it is not offline)."),
            foreground=tokens.themed(tokens.DANGER_TEXT),
            wraplength=px(680),
            justify="left",
        ).grid(row=11, column=0, columnspan=3, sticky="w", padx=8, pady=(4, 4))

        gc.columnconfigure(1, weight=1)

        # Initialise the dynamic bits (bucket enable/disable + usage label).
        self._refresh_gcloud_dynamic()
        self._refresh_gcloud_usage()

        return gc

    def _slider_row(self, parent, label: str, var, lo, hi, _step, row: int, *, is_float: bool = False):
        """Build one label/scale/value-echo row; return the 3 widgets.

        Returned so a caller with a parent enable/disable toggle (e.g. the
        VAD "Enable" checkbox) can grey the whole row out — see
        ``_sync_vad_controls_state``.
        """
        row_label = ttk.Label(parent, text=label)
        row_label.grid(row=row, column=0, sticky="w", padx=8, pady=4)
        scale = ttk.Scale(parent, from_=lo, to=hi, variable=var, orient="horizontal", length=px(240))
        scale.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
        echo_var = tk.StringVar(value=f"{float(var.get()):.2f}" if is_float else str(int(var.get())))

        def _refresh(*_):
            echo_var.set(f"{float(var.get()):.2f}" if is_float else str(int(var.get())))

        var.trace_add("write", _refresh)
        echo_label = ttk.Label(parent, textvariable=echo_var, width=8)
        echo_label.grid(row=row, column=2, padx=8, pady=4)
        parent.columnconfigure(1, weight=1)
        return row_label, scale, echo_label

    def _show_model_info(self) -> None:
        """Show a small modal with the SELECTED model's description.

        Reads the catalog entry for whichever slug the combobox currently
        shows and displays its label, description, and approximate size.
        """
        slug = self._model_label_to_slug.get(self._model_display.get())
        if not slug:
            return
        info = catalog_entry_info(self.app.app_config, slug)
        if info is None:
            return

        top = tk.Toplevel(self)
        top.title(_("Model info"))
        top.transient(self)
        top.resizable(False, False)
        frame = ttk.Frame(top, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame, text=info["label"], font=("", 10, "bold"),
            wraplength=px(420), justify="left",
        ).pack(anchor="w", pady=(0, 8))

        body = info["info"] or _("No description available.")
        size_gb = info["approx_size_gb"]
        if size_gb:
            body = _(
                "{description}\n\nApprox. download size: ~{size} GB",
                description=body, size=f"{size_gb:g}",
            )

        ttk.Label(
            frame, text=body, wraplength=px(420), justify="left",
        ).pack(anchor="w")

        ttk.Button(frame, text=_("Close"), command=top.destroy).pack(
            anchor="e", pady=(14, 0)
        )
        place_over(top, self)
        top.update_idletasks()
        # The popup takes the grab (a child of a grabbing window gets no
        # clicks on macOS) and hands it back on close — without the
        # hand-over, closing it left this dialog non-modal for good.
        take_grab_over(self, top)

    def _model_downloaded(self, slug: str) -> bool:
        """True when the model's weights are already on disk under the
        configured hub folder, so the dropdown can mark it downloaded.

        Delegates to core.model_manager.model_downloaded (shared with the
        Transcribe tab's quick model picker) -- kept as a thin instance
        method so existing tests can still monkeypatch it per-instance.
        """
        selection = dict(self.app.app_config, transcribe_backend=self._selected_backend())
        return model_downloaded(selection, slug)

    def _resolved_hub_folder(self) -> str:
        """The model folder actually in effect right now: the configured
        ``hub_folder``, or the default per-user cache location when unset."""
        from core import hub as _hub

        return (self.app.app_config.get("hub_folder") or "").strip() or str(
            _hub.default_hub_folder()
        )

    def _refresh_model_picker_labels(self) -> None:
        """Rebuild the Whisper-model combobox's values/status after the
        model folder changes -- a different folder may already contain a
        model that showed "needs download" a moment ago, or vice versa."""
        combo = getattr(self, "_model_combo", None)
        if combo is None:
            return
        current_slug = self._model_label_to_slug.get(
            self._model_display.get(), self._model_display.get()
        )
        labeled = [
            (slug, _model_choice_label(
                localize_model_label(self.app.app_config, slug, base), self._model_downloaded(slug)))
            for slug, base in catalog_models(self.app.app_config)
        ]
        self._model_slug_to_label = {slug: lbl for slug, lbl in labeled}
        self._model_label_to_slug = {lbl: slug for slug, lbl in labeled}
        combo["values"] = [lbl for _slug, lbl in labeled]
        self._model_display.set(
            self._model_slug_to_label.get(current_slug, current_slug)
        )
        self._sync_model_picker_engine_state()

    def _change_model_folder(self) -> None:
        """Open the model-folder picker -- the same dialog first-run setup
        uses, pre-filled with the folder currently in effect.

        HubSetupDialog persists immediately on OK (writes hub_folder +
        model_path and saves to disk itself), independent of this dialog's
        own Save/Cancel -- matching every other on-demand action button
        here (Download now, Get whisper.cpp model, Install AI model, ...).
        "Skip for now" must NOT be treated as a change: HubSetupDialog's
        own _on_cancel still calls on_done (with the default path, so a
        first-run caller always gets something to proceed with), so the
        dialog's own ``saved`` flag -- not merely "on_done fired" -- is
        what tells a real pick apart from a dismiss.
        """
        from app.dialogs.hub_setup import HubSetupDialog
        from core.task_settings import model_selection

        holder: dict[str, Any] = {}
        live = self.app.app_config
        candidate = live.copy()

        def _on_done(path: str) -> None:
            dlg = holder.get("dlg")
            if dlg is not None and not getattr(dlg, "saved", False):
                return  # "Skip for now" -- nothing was actually changed
            # The picker also allows session-only choices on first launch.
            # Advanced adopts a change only after successful persistence.
            previous = model_selection(live)
            for key in ("hub_folder", "model_path"):
                live[key] = candidate[key]
                if isinstance(live, LoadedConfig) and live._config_baseline is not None:
                    live._config_baseline[key] = candidate[key]
            if model_selection(live) != previous:
                self.app.transcription_service.restart_when_idle()
            self._hub_folder_display.set(path)
            self._refresh_model_picker_labels()
            refresh = getattr(self.app, "_refresh_model_selector", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:  # noqa: BLE001
                    pass

        holder["dlg"] = HubSetupDialog(self, candidate, on_done=_on_done)

    def _storage_ready(self) -> bool:
        """Recheck on the UI thread before publishing, including newly opened windows."""
        from core import language_model_fetch, optional_deps, yt_dlp_update

        app = self.app
        history = app.history
        service = getattr(app, "transcription_service", None)
        return bool(
            not app._jobs_active() and not app._server_is_running()
            and not any(getattr(app, name, None) for name in (
                "_closing", "_server_busy", "live_session", "vc_busy", "vc_recorder",
                "vc_confirm_open", "_model_question_open", "_live_startup", "_live_model_downloading",
            ))
            and not any(job.is_alive() for job in _model_jobs)
            and (service is None or (not service.model_load_pending()
                 and all(w.get("task") is None for w in service.active_workers())))
            and not language_model_fetch.busy() and yt_dlp_update.wait_while_updating(0)
            and not yt_dlp_update.downloads_running()
            and optional_deps.wait_until_idle(0)
            and history is not None and history.claim_instance_lock() and history._instance_lock is not None
        )

    def _remove_picture_models(self, row: ttk.Frame) -> None:
        from tkinter import messagebox

        from core import picture_reader as reader
        from core.verified_download import DownloadError, exclusive_lock

        title = _("Picture subtitles") + " · " + _("Models")
        if not messagebox.askyesno(_("Remove"), title, default="no", parent=self):
            return
        busy = _("Stop active jobs and close other app windows.")
        try:
            if not reader.MODEL_LOCK.acquire(blocking=False):
                raise DownloadError(busy)
            try:
                folder = reader.model_dir()
                if folder.is_symlink() or getattr(folder, "is_junction", lambda: False)():
                    raise OSError("Unexpected reader folder link")
                with exclusive_lock(folder / ".lock", "Reader busy", strict=True):
                    for path in reader.model_files(folder):
                        path.unlink(missing_ok=True)
            finally:
                reader.MODEL_LOCK.release()
        except DownloadError:
            messagebox.showwarning(title, busy, parent=self)
        except OSError:
            messagebox.showwarning(title, _("Failed."), parent=self)
        else:
            row.grid_remove()

    def _use_default_storage(self) -> None:
        from tkinter import messagebox

        title = _("Models, optional components and temporary media")
        if not messagebox.askyesno(
            title, _("Use default storage? Files stay where they are. Restart the app afterwards."),
            parent=self, default="no",
        ):
            return
        if not self._storage_ready():
            busy = _("Stop active jobs and close other app windows.")
            if self.app._server_is_running():
                busy += "\n\n" + _("Stop web access")
            messagebox.showwarning(title, busy, parent=self)
            return
        service = self.app.transcription_service
        for worker in service.idle_workers():
            service.retire_worker(worker)
        try:
            changes = storage.use_default(self.app.app_config)
        except storage.StorageBusy:
            messagebox.showwarning(_("Settings not saved"), _("Stop active jobs and close other app windows."),
                                   parent=self)
            return
        except OSError as error:
            messagebox.showerror(_("Settings not saved"), str(error), parent=self)
            return
        self._adopt_move(storage.MoveResult(changes, True))

    def _move_storage(self) -> None:
        from tkinter import filedialog, messagebox

        from app.dialogs.quick_start import probe_storage, space_text, storage_error

        title = _("Models, optional components and temporary media")
        busy = _("Stop active jobs and close other app windows.")
        if not self._storage_ready():
            if self.app._server_is_running():
                busy += "\n\n" + _("Stop web access")
            messagebox.showwarning(title, busy, parent=self)
            return
        folder = filedialog.askdirectory(parent=self, title=title, mustexist=True)
        if not folder:
            return
        parent = Path(folder).absolute()
        root = storage.new_folder(parent)
        self._move_button.configure(text=_("Checking…"), state="disabled")

        def confirm(free: int | Exception) -> None:
            self._move_button.configure(text=_("Move files…"), state="normal")
            if isinstance(free, Exception):
                storage_error(self, parent, free)
                return
            question = _("Move models and components to {folder}? New temporary files will go there too.",
                         folder=root)
            if not messagebox.askyesno(title, space_text(parent, free) + "\n\n" + question,
                                       parent=self, default="no"):
                return
            if not self._storage_ready():
                messagebox.showwarning(title, busy, parent=self)
                return
            # An idle worker keeps its model paths until it exits. The next
            # transcription will start a fresh one from the saved settings.
            service = self.app.transcription_service
            for worker in service.idle_workers():
                service.retire_worker(worker)
            self._run_storage_move(root, title, busy)

        probe_storage(self, parent, confirm)

    def _run_storage_move(self, root: Path, title: str, busy: str) -> None:
        from tkinter import messagebox

        from app.dialogs.quick_start import storage_error

        progress = tk.Toplevel(self)
        progress.title(title)
        progress.transient(self)
        ttk.Label(progress, text=_("Moving files…")).pack(padx=18, pady=10)
        ttk.Label(progress, text=str(root), wraplength=px(430)).pack(padx=18, pady=(0, 10))
        bar = ttk.Progressbar(progress, mode="indeterminate", length=px(280))
        bar.pack(padx=18, pady=(0, 14))
        bar.start()
        snapshot = copy.deepcopy(dict(self.app.app_config))
        request = threading.Event()
        reply = threading.Event()
        cancelled = threading.Event()
        approved = False
        outcome: list[storage.MoveResult | Exception] = []

        def cancel() -> None:
            if reply.is_set():
                return
            cancelled.set()
            reply.set()
            cancel_button.configure(text=_("Cancelling…"), state="disabled")

        cancel_button = ttk.Button(progress, text=_("Cancel"), command=cancel)
        cancel_button.pack(pady=(0, 10))
        progress.protocol("WM_DELETE_WINDOW", cancel)
        progress.bind("<Escape>", lambda event: cancel())
        take_grab_over(self, progress)
        cancel_button.focus_set()

        def ready() -> bool:
            # A closed window cannot authorize removing any originals.
            request.set()
            return reply.wait(30) and approved

        def work() -> None:
            try:
                outcome.append(storage.move_files(snapshot, root, ready, cancelled=cancelled.is_set))
            except Exception as error:
                outcome.append(error)

        def poll() -> None:
            nonlocal approved
            if request.is_set() and not reply.is_set():
                try:
                    approved = self._storage_ready()
                except Exception:
                    logger.exception("Could not check for active jobs during the storage move")
                finally:
                    reply.set()
                cancel_button.configure(state="disabled")
            if not outcome:
                progress.after(100, poll)
                return
            bar.stop()
            progress.destroy()
            result = outcome[0]
            if cancelled.is_set() and isinstance(result, (storage.MoveCancelled, storage.StorageBusy)):
                messagebox.showinfo(title, _("Cancelled. A partial copy may remain in {folder}.", folder=root),
                                    parent=self)
                return
            if isinstance(result, storage.StorageBusy):
                messagebox.showwarning(title, busy, parent=self)
            elif isinstance(result, Exception):
                storage_error(self, root, result)
            else:
                self._adopt_move(result)
                note = (_("Some originals were kept. Restart the app before using the new folder.")
                        if result.kept else _("Files moved. Restart the app to finish."))
                messagebox.showinfo(title, note + "\n\n" + str(root), parent=self)

        try:
            threading.Thread(target=work, daemon=True, name="storage-move").start()
        except RuntimeError as error:
            outcome.append(error)
        progress.after(100, poll)

    def _adopt_move(self, result: storage.MoveResult) -> None:
        from core import optional_deps
        from core.config import LoadedConfig

        cfg = self.app.app_config
        cfg.update(result.changes)
        if isinstance(cfg, LoadedConfig) and cfg._config_baseline is not None:
            cfg._config_baseline.update(copy.deepcopy(result.changes))
        self._hub_folder_display.set(self._resolved_hub_folder())
        self._storage_display.set(cfg["storage_folder"] or _("Default"))
        self._default_storage_button.configure(state="normal" if cfg["storage_folder"] else "disabled")
        try:
            optional_deps.activate()
        except OSError:
            logger.warning("Could not activate moved packages before restart", exc_info=True)
        self._refresh_model_picker_labels()
        self.app._refresh_model_selector()

    def _open_model_folder(self) -> None:
        """Reveal the current model folder in the OS file manager."""
        from app.widgets.platform import open_folder

        open_folder(self._hub_folder_display.get().strip(), parent=self)

    def _download_selected_model(self) -> None:
        """Download / install the model chosen in the picker, on demand —
        instead of waiting for the first transcription to trigger it."""
        slug = self._model_label_to_slug.get(self._model_display.get())
        if not slug:
            return
        entry = catalog_resolve_entry(self.app.app_config, slug)
        if entry is None:
            return
        if self._model_downloaded(slug):
            self.app.log(for_person(_("Already downloaded."), detail="That model is already downloaded."))
            return
        # Save every visible choice together, including a pending switch
        # away from a cloud engine. A failed save leaves Advanced open.
        AdvancedDialog._save_and_close(self, download=True)

    def _on_restore_defaults(self) -> None:
        self._restore_transcription_defaults()
        notify(self, _("The defaults are back. Click Save to keep them."))

    def _restore_transcription_defaults(self) -> None:
        """Reset per-job transcription tuning knobs to `DEFAULT_CONFIG`.

        Scoped like Voice-Pro's own per-panel "Load Defaults" button: only
        the settings that shape a single transcription run. Deliberately
        excludes output formats, initial_prompt/hotwords (user-authored
        text), model/backend choice, watched folder, and every credential
        field - those are persistent choices a silent reset shouldn't
        touch, not experiments a user wants to undo.
        """
        self._vad_enabled.set(True)
        self._vad_min_silence.set(500)
        self._vad_threshold.set(0.5)
        self._vad_speech_pad.set(400)
        self._sync_vad_controls_state()
        self._gpu_temperature_enabled.set(DEFAULT_CONFIG["gpu_temperature_limit_enabled"])
        self._gpu_temperature_c.set(str(DEFAULT_CONFIG["gpu_temperature_limit_c"]))
        self._hallucination_detect.set(True)
        self._alignment_enabled.set(False)
        self._demucs_enabled.set(False)
        self._denoise_enabled.set(False)
        self._denoise_level.set("auto")
        self._auto_chapters_enabled.set(True)
        self._sync_denoise_level_state()
        # GPU batch size has no control here any more; queue its reset so a
        # value tuned in an older version can't linger invisibly. Applied by
        # _save_and_close, like everything else above.
        self._reset_hidden_tuning = True

    def _save_and_close(self, *, download: bool = False) -> None:
        # A warning runs a nested event loop. Let callbacks save their own
        # changes before taking our snapshot or touching any live settings.
        new_watched = (self._watched_folder.get() or "").strip()
        new_watched_enabled = bool(self._watched_folder_enabled.get())
        if new_watched and new_watched_enabled:
            try:
                new_watched = typed_folder(new_watched)
            except OSError as error:
                from app.dialogs.quick_start import storage_error
                storage_error(self, Path(new_watched), error)
                return
        from core import finish_hooks
        vault = finish_hooks.strip_path_quotes(self._obsidian_vault_dir.get())
        resolved = finish_hooks.resolve_vault_dir(vault) if vault else ""
        if vault and not (resolved and os.path.isdir(resolved)):
            from tkinter import messagebox
            messagebox.showwarning(
                _("Obsidian folder"),
                _("This folder was not found. No note is written until it exists."),
                parent=self,
            )
        if self._unusable_corrections():
            return
        typed = self._gpu_temperature_c.get().strip()
        degrees = read_number(re.sub(r"\s*(\u00b0\s*[Cc]?|\u2103|[Cc])$", "", typed))
        if degrees is None:
            from tkinter import messagebox
            self._gpu_temperature_c.set(str(gpu_temperature_ceiling(self.app.app_config)))
            self._show(self._gpu_temperature_box)
            self._gpu_temperature_box.focus_set()
            messagebox.showwarning(
                _("Limit GPU temperature"), _("invalid or out of range"), parent=self)
            return
        cfg = self.app.app_config
        # A failed save puts these values back, so the dialog (left open)
        # and a retry see exactly what they saw before this click.
        before = copy.deepcopy(dict(cfg))
        cfg["vad_enabled"] = bool(self._vad_enabled.get())
        cfg["gpu_temperature_limit_enabled"] = bool(self._gpu_temperature_enabled.get())
        cfg["gpu_temperature_limit_c"] = gpu_temperature_ceiling({"gpu_temperature_limit_c": degrees})
        cfg["vad_min_silence_ms"] = int(self._vad_min_silence.get())
        cfg["vad_threshold"] = round(float(self._vad_threshold.get()), 2)
        cfg["vad_speech_pad_ms"] = int(self._vad_speech_pad.get())
        formats = [name for name, v in self._format_vars.items() if v.get()]
        # Registry order differs from saved order. Preserve an untouched
        # list, including any names this version does not offer.
        previous = set(cfg.get("output_formats") or [])
        if set(formats) != previous.intersection(self._format_vars) or not previous:
            cfg["output_formats"] = formats or ["srt"]
        # Settings with no control in this dialog are left exactly as they
        # are: batch_size (GPU tuning; only "Restore transcription defaults"
        # resets it), output_filename_template (config.json only), and
        # auto_transcribe_after_download (the Download tab's own
        # checkbox saves it). Writing stale copies here would clobber them.
        if self._reset_hidden_tuning:
            cfg["batch_size"] = DEFAULT_CONFIG["batch_size"]
        cfg["initial_prompt"] = self._initial_prompt.get().strip()
        cfg["hotwords"] = self._hotwords.get().strip()
        rules = self._edited_corrections()
        if rules is not None:
            cfg["corrections"] = rules
        cfg["sponsorblock_categories"] = [c for c, v in self._sb_vars.items() if v.get()]
        if self._cookies_browser.get() != self._cookies_browser_initial:
            cfg["cookies_from_browser"] = cookie_browser_value(self._cookies_browser.get())
        cfg["yt_dlp_update_mode"] = str(self._yt_dlp_update_mode.get())
        cfg["download_caption_choice"] = str(self._caption_choice_var.get())
        _old_backend = str(cfg.get("transcribe_backend") or "")
        cfg["transcribe_backend"] = (
            engine_value_for_label(self._backend_display.get()) or "faster_whisper"
        )
        _backend_changed = cfg["transcribe_backend"] != _old_backend
        if _backend_changed:
            from core.backends import mlx_whisper_be

            if mlx_whisper_be.is_apple_silicon():
                # The opt-out from (or back into) the automatic Apple-silicon engine.
                cfg["apple_silicon_engine"] = cfg["transcribe_backend"] == "mlx_whisper"
        if (scribe_key := getattr(self, "_scribe_key", None)) is not None:
            cfg["scribe_api_key"] = scribe_key.get().strip()
        cfg["cloud_stt_api_key"] = self._cloud_api_key.get().strip()
        cfg["cloud_stt_model"] = (
            self._cloud_model.get().strip() or "gemini-3.5-flash"
        )
        # Google Cloud Speech-to-Text (service-account) settings.
        cfg["gcloud_stt_credentials_json"] = (
            self._gcloud_credentials.get() or ""
        ).strip()
        cfg["gcloud_stt_batch_mode"] = bool(self._gcloud_batch_mode.get())
        cfg["gcloud_stt_bucket"] = (self._gcloud_bucket.get() or "").strip()
        cfg["gcloud_stt_diarization"] = bool(self._gcloud_diarization.get())
        # NVIDIA Parakeet / FastConformer (local transformers) settings.
        cfg["nvidia_asr_model_id"] = self._nvidia_model_id.get().strip()
        tiny_language = getattr(self, "_tiny_language", None)
        if tiny_language is not None and (cfg["transcribe_backend"] == "tinyasr" or TINY_LANGUAGE_KEY in cfg):
            cfg[TINY_LANGUAGE_KEY] = tiny_language.get()
        kirinki_language = getattr(self, "_kirinki_language", None)
        if kirinki_language is not None and (cfg["transcribe_backend"] == "kirinki" or KIRINKI_LANGUAGE_KEY in cfg):
            cfg[KIRINKI_LANGUAGE_KEY] = kirinki_language.get()
        alignment = "stable_ts" if self._alignment_enabled.get() else "none"
        # Missing means off. Materializing it in a merged save would undo
        # another window's later choice even when the box was untouched.
        if self._reset_hidden_tuning or alignment != "none" or "alignment" in cfg or not isinstance(cfg, LoadedConfig):
            cfg["alignment"] = alignment
        cfg["hallucination_detect_enabled"] = bool(self._hallucination_detect.get())
        cfg["demucs_enabled"] = bool(self._demucs_enabled.get())
        cfg["denoise_enabled"] = bool(self._denoise_enabled.get())
        cfg["denoise_level"] = (self._denoise_level.get() or "auto").strip().lower()
        cfg["ai_enabled"] = bool(self._ai_enabled.get())
        cfg["llm_provider"] = _llm_provider_value(self._llm_provider_display.get() or "")
        cfg["llm_remote_base_url"] = self._llm_remote_base_url.get().strip()
        cfg["llm_remote_api_key"] = self._llm_remote_api_key.get().strip()
        cfg["llm_remote_model"] = self._llm_remote_model.get().strip()
        cfg["auto_chapters_enabled"] = bool(self._auto_chapters_enabled.get())
        # Model picker — convert the displayed label back to the
        # registry slug and rewrite cfg["model"] + cfg["model_path"]
        # when the user picked something different. Setting
        # model_path to "" forces _apply_runtime_fallbacks to point
        # at the right cache folder for the new model.
        chosen_label = self._model_display.get() or ""
        new_slug = self._model_label_to_slug.get(chosen_label)
        _model_changed = False
        if new_slug and (download or new_slug != cfg.get("whisper_model")):
            entry = catalog_resolve_entry(cfg, new_slug)
            if entry is not None:
                cfg["whisper_model"] = new_slug
                cfg["model"] = entry
                cfg["model_path"] = ""
                # The live worker is restarted after the save succeeded (see
                # below): it loads the model once at spawn and keeps it hot,
                # so rewriting cfg alone leaves it serving the previous model.
                _model_changed = True
            else:
                self.app.log(for_details(f"Unknown model slug {new_slug!r}; keeping current model."))
        if _backend_changed or cfg.get("whisper_model") != before.get("whisper_model") or (
                str(cfg.get("nvidia_asr_model_id") or "") != str(before.get("nvidia_asr_model_id") or "")):
            cfg["model_choice"] = "manual"
        at_open = getattr(self, "_switches_at_open", {})
        for key, var in (
            ("telemetry_opt_in", self._telemetry_opt_in),
            (offline.CONFIG_KEY, self._work_offline),
            ("prevent_idle_sleep", self._prevent_idle_sleep),
            ("update_check_enabled", self._update_check_enabled),
        ):
            value = bool(var.get())
            if at_open.get(key) != value:
                cfg[key] = value
        # Written only when the pick changed here (like the switches above); getattr for the
        # stand-in dialogs of the tests that build no picker.
        ui_language_changed = False
        ui_language_display = getattr(self, "_ui_language_display", None)
        if ui_language_display is not None and (
                ui_language_display.get() != getattr(self, "_ui_language_at_open", None)):
            picked = self._ui_language_value(ui_language_display.get())
            if picked is not None:
                cfg["ui_language"] = picked
                ui_language_changed = True
        theme_changed = self._theme.get() != self._theme_at_open
        if theme_changed:
            cfg["theme"] = self._theme.get()
        if getattr(self, "_tray_supported", True):
            # A disabled option keeps what config.json holds (it may be a
            # copy from another machine) instead of overwriting it.
            cfg["minimise_to_tray"] = bool(self._minimise_to_tray.get())
        cfg[tts_plan.NO_LIMIT_KEY] = bool(self._tts_no_text_limit.get())
        cfg[subtitle_edit.CONFIG_KEY] = (self._subtitle_edit_path.get() or "").strip()
        cfg["obsidian_vault_dir"] = vault
        cfg["finish_webhook_url"] = (self._finish_webhook_url.get() or "").strip()
        cfg["finish_webhook_secret"] = webhook_secret_from_input(
            self._finish_webhook_secret.get())
        cfg["finish_webhook_include_text"] = bool(self._finish_webhook_include_text.get())
        watched_changed = (
            cfg.get("watched_folder", "") != new_watched
            or bool(cfg.get("watched_folder_enabled", False)) != new_watched_enabled
        )
        cfg["watched_folder"] = new_watched
        cfg["watched_folder_enabled"] = new_watched_enabled
        # Restrict changes made by the dialog, including Restore defaults.
        # Leave computed paths (e.g. a resolved Tiny cache) intact.
        for key, value in distribution.runtime_overrides().items():
            if cfg.get(key) != before.get(key):
                cfg[key] = value
        turned_stats_off = bool(before.get("telemetry_opt_in", True)) and not cfg.get("telemetry_opt_in", True)
        revoked_install_id = cfg.get("install_id")
        if turned_stats_off and "install_id" in cfg:
            cfg["install_id"] = ""
        # Save + Download explicitly selects the displayed local engine,
        # model and hub together, even if another window changed one of
        # them while this dialog was open. Keep unrelated merge tracking.
        candidate = cfg
        if download and isinstance(cfg, LoadedConfig):
            candidate = cfg.copy()
            if candidate._config_baseline is not None:
                for field in ("transcribe_backend", "whisper_model", "model", "model_path", "hub_folder"):
                    candidate._config_baseline.pop(field, None)
        try:
            save_config(candidate)
            if candidate is not cfg and isinstance(cfg, LoadedConfig) and isinstance(candidate, LoadedConfig):
                cfg.update(candidate)
                cfg._config_baseline = candidate._config_baseline
        except Exception as e:  # noqa: BLE001
            # Stay open: closing would look like a successful save. Undo the
            # unsaved values in memory: a later save from elsewhere must not
            # write them silently, and a retry must still see what changed.
            cfg.clear()
            cfg.update(before)
            logger.exception("Failed to save settings")
            self.app.log(for_details(f"Failed to save settings: {e}"))  # the box below says it
            from tkinter import messagebox
            messagebox.showerror(
                _("Settings not saved"),
                _(
                    "The settings could not be saved:\n{error}\n\n"
                    "Close other programs that may be using the settings file, "
                    "then click Save again.",
                    error=e,
                ),
                parent=self,
            )
            return
        # A restart question or another modal can run scheduled downloads
        # before the caller's wait_window returns. Apply the saved switch now.
        sync_offline = getattr(self.app, "_sync_offline_menu", None)
        if callable(sync_offline):
            sync_offline()
        graphics = getattr(self, "_graphics", None)
        graphics_changed = (graphics is not None and graphics.get() != self._graphics_original
                            and (not graphics.get() or cfg["transcribe_backend"] == "whisper_cpp"))
        if graphics_changed:
            from core.backends import vulkan_probe

            try:
                if self._graphics.get():
                    vulkan_probe.enable()
                else:
                    vulkan_probe.disable()
            except (OSError, RuntimeError):
                from tkinter import messagebox
                messagebox.showerror(_("Advanced settings"), _("Could not save your hardware preference."),
                                     parent=self)
                graphics_changed = False
        if download and offline.flag_from(cfg):
            download = False
            self.app.log(for_person(
                _("Not downloaded yet, and Work offline is on: turn it off to download this model."),
                detail=offline.message("downloading the model"), problem=True))
        from app.dialogs.transcript_viewer import refresh_ai_status
        refresh_ai_status(self.app)
        if turned_stats_off:
            forget_install_id(cfg, revoked_install_id=revoked_install_id)
        if theme_changed:
            self.app.theme_var.set(cfg["theme"])
            self.app.apply_theme()
        if _model_changed and not download and new_slug:
            waits = "" if self._model_downloaded(new_slug) else (
                " The new model will download on the next transcription.")
            self.app.log(for_details(f"Whisper model changed to {new_slug}.{waits}"))
        # A model or engine change needs a fresh worker: the live worker
        # snapshots transcribe_backend and loads the model once at spawn, so
        # rewriting cfg alone keeps the old engine / model running until the
        # process restarts. stop_all() forces a fresh worker on the next
        # transcribe. It runs only after the save worked (a failed save must
        # leave a running transcription alone), and it asks first when a job
        # is running: stop_all() is a hard terminate, not the cooperative
        # per-task Cancel. Declining still saves the choice above; the active
        # job finishes on its current worker, which is then marked stale so the
        # service replaces it once it is idle (restart_when_idle).
        if download and not _backend_changed:
            # Downloading can take a while. Let current jobs finish.
            self.app.transcription_service.restart_when_idle()
        elif _backend_changed or _model_changed:
            confirm = getattr(self.app, "_confirm_backend_switch", None)
            if not callable(confirm):
                restart = True
            elif _backend_changed:
                restart = confirm(self)
            else:
                # kind "model" = app.app.BACKEND_SWITCH_MODEL (the prompt's text lives there).
                restart = confirm(self, kind="model")
            what = (
                f"Transcription engine changed to {cfg['transcribe_backend']}"
                if _backend_changed else "Whisper model changed"
            )
            if restart:
                try:
                    self.app.transcription_service.stop_all()
                except Exception as e:  # noqa: BLE001
                    self.app.log(f"Could not restart the transcription worker: {e}")
                if _backend_changed:
                    self.app.log(for_details(
                        f"{what}. The new engine will be used on the next "
                        "transcription."
                    ))
            else:
                try:
                    self.app.transcription_service.restart_when_idle()
                except Exception as e:  # noqa: BLE001
                    self.app.log(
                        f"Could not schedule the worker restart: {e}. "
                        "The change applies after the app is restarted."
                    )
                else:
                    self.app.log(for_details(
                        f"{what}; the current worker keeps running its active job "
                        "and is replaced once it's free."
                    ))
        else:
            # These engines cache their options at load. Let active work finish
            # but retire the old instance before handing it another recording.
            cached_keys = {
                "google_cloud_stt": (
                    "gcloud_stt_credentials_json", "gcloud_stt_bucket",
                    "gcloud_stt_batch_mode", "gcloud_stt_diarization",
                ),
                "scribe": ("scribe_api_key",),
                "cloud_stt": ("cloud_stt_model", "cloud_stt_api_key"),
                "nvidia_asr": ("nvidia_asr_model_id",),
            }.get(cfg["transcribe_backend"], ())
            if graphics_changed or any(before.get(key) != cfg[key] for key in cached_keys):
                self.app.transcription_service.restart_when_idle()
        # Refresh the Transcribe-tab engine + model pickers to match what was
        # just saved (backend, model, and/or model folder may have changed).
        _refresh = getattr(self.app, "_refresh_engine_selector", None)
        if callable(_refresh):
            try:
                _refresh()
            except Exception:  # noqa: BLE001
                pass
        _refresh_model = getattr(self.app, "_refresh_model_selector", None)
        if callable(_refresh_model):
            try:
                _refresh_model()
            except Exception:  # noqa: BLE001
                pass
        # The Download tab has its own copy of the cookies picker.
        _sync_cookies = getattr(self.app, "sync_cookies_browser_from_config", None)
        if callable(_sync_cookies):
            try:
                _sync_cookies()
            except Exception:  # noqa: BLE001
                pass
        # Restart the folder watcher when its settings changed.
        if watched_changed:
            restart = getattr(self.app, "_restart_watched_folder", None)
            if callable(restart):
                try:
                    restart()
                except Exception as e:  # noqa: BLE001
                    self.app.log(f"Watched-folder restart failed: {e}")
        self._teardown_mousewheel()
        self.destroy()
        if download:
            def download_then_offer_restart() -> None:
                if getattr(self.app, "_closing", False):
                    return
                if not offline.is_offline():
                    self.app.download_model_now()
                if ui_language_changed and not getattr(self.app, "_closing", False):
                    self._notify_ui_language_restart(str(cfg["ui_language"]))

            self.app.after(0, download_then_offer_restart)
            return
        # After the dialog is gone: "Restart now" closes the whole app.
        if ui_language_changed:
            self._notify_ui_language_restart(str(cfg["ui_language"]))

    def _notify_ui_language_restart(self, value: str) -> None:
        """After a saved language change: say when it applies (or ask to restart now)."""
        from app.dialogs import ui_language

        ui_language.offer_restart(self.app, value, notifier=notify)

    def _teardown_mousewheel(self) -> None:
        """Drop the global mousewheel binds before the dialog is destroyed.

        bind_wheel_while_inside uses bind_all (a GLOBAL bind) on <Enter> and
        only releases it on <Leave>. If the dialog is closed while the pointer
        is still over the canvas, <Leave> never fires and the global bind keeps
        pointing at the now-destroyed canvas — a stray callback on every
        subsequent scroll. Both close paths call this first."""
        canvas = getattr(self, "_scroll_canvas", None)
        if canvas is None:
            return
        try:
            canvas.unbind_all("<MouseWheel>")
            canvas.unbind_all("<Button-4>")
            canvas.unbind_all("<Button-5>")
        except Exception:  # noqa: BLE001
            pass

    def _on_close(self) -> None:
        if self._edits() != self._edits_at_open:
            from tkinter import messagebox
            if not messagebox.askyesno(
                _("Advanced settings"), _("Discard changes?"), parent=self, default="no",
            ):
                return
        self._teardown_mousewheel()
        self.destroy()

    def _browse_watched_folder(self) -> None:
        from tkinter import filedialog
        folder = filedialog.askdirectory(parent=self, title=_("Choose a folder to watch"))
        if folder:
            self._watched_folder.set(folder)

    def _open_hardware_wizard(self) -> None:
        """Launch the hardware autodetect wizard.

        The wizard probes CUDA / NPU / DirectML / CPU, persists the
        winning tier to ``%LOCALAPPDATA%\\WhisperTranscriberSuite\\hardware.json``,
        and ``core.transcriber.detect_device`` reads that file on the
        next model load. The dialog is non-modal so the user can keep
        the Advanced window open while it runs.
        """
        try:
            from app.widgets.hardware_wizard import HardwareWizard
        except Exception as e:  # noqa: BLE001
            self.app.log(for_person(_("Unavailable: {reason}", reason=_("Hardware")), problem=True,
                                    detail=f"Hardware wizard unavailable: {e}"))
            return
        try:
            offer = (self._graphics_supported and not self._graphics.get()
                     and self._selected_backend() in ("faster_whisper", "whisper_cpp"))
            HardwareWizard(self, app=self.app, graphics=self._try_graphics if offer else None)
        except Exception as e:  # noqa: BLE001
            self.app.log(f"Hardware wizard failed to launch: {e}")

    def _try_graphics(self) -> None:
        """Stage only a tested choice. Closing either dialog never enables it."""
        from queue import SimpleQueue
        from tkinter import messagebox
        from app.widgets.hardware_wizard import graphics_offer
        from core.backends import vulkan_probe, whisper_cpp

        if self._graphics.get():
            self._graphics.set(False)
            self._graphics_btn.configure(text=graphics_offer())
            self._graphics_note.configure(text="")
            return
        # An empty preference means whisper.cpp's own cache. The displayed
        # default is the Faster-Whisper hub, a different folder.
        hub = str(self.app.app_config.get("hub_folder") or "")
        cancel = threading.Event()
        events: SimpleQueue[str | float | Path] = SimpleQueue()

        def run(*, check_folder: bool = False) -> None:
            try:
                if check_folder:
                    events.put(whisper_cpp.model_path_for_load(hub).parent)
                else:
                    events.put(float(vulkan_probe.benchmark(hub, cancel, events.put)))
            except Exception as exc:  # a driver or download can fail independently
                events.put("offline" if offline.is_refusal(exc) else "failed")

        def start(*, check_folder: bool = False) -> None:
            try:
                _start_model_job(lambda: run(check_folder=check_folder), "graphics-test")
            except RuntimeError:
                events.put("failed")

        progress = self._graphics_progress = tk.Toplevel(self)
        progress.transient(self)
        progress.title(_("Use the graphics chip (AMD, Intel)"))
        label = ttk.Label(progress, text=_("Checking…"), width=44, anchor="center")
        label.pack(padx=16, pady=12)
        bar = ttk.Progressbar(progress, mode="indeterminate")
        bar.pack(fill="x", padx=16)
        bar.start()
        ttk.Button(progress, text=_("Cancel"), command=progress.destroy).pack(pady=12)
        progress.bind("<Escape>", lambda _e: progress.destroy())

        def closed(event: tk.Event) -> None:
            if event.widget is progress:
                cancel.set()
                self._graphics_progress = None

        progress.bind("<Destroy>", closed)
        place_over(progress, self)
        take_grab_over(self, progress)

        def poll() -> None:
            while not events.empty():
                result = events.get()
                if isinstance(result, Path):
                    if not messagebox.askyesno(
                        _("Use the graphics chip (AMD, Intel)"),
                        _("Test whisper.cpp on a sample with the processor and graphics chip? "
                          "Save uses the chip if at least 15% faster.\n\n"
                          "Missing files: 39 MB from NuGet (MIT) to the app cache, "
                          "1.1 GB model to {folder}.", folder=str(result)),
                        default="no", parent=progress,
                    ):
                        progress.destroy()
                        return
                    if cancel.is_set():
                        return
                    start()
                    continue
                if result in ("model", "runtime", "test"):
                    label.configure(text=_("Testing speed…") if result == "test" else _("Downloading…"))
                    continue
                progress.destroy()
                if isinstance(result, float) and result >= 1.15:
                    self._graphics.set(True)
                    self._graphics_btn.configure(text=_("Use the processor instead"))
                    self._backend_display.set(_BACKEND_VALUE_TO_LABEL["whisper_cpp"])
                    note = _("Graphics chip: {speed}× the processor speed. Choose Save to use it.",
                             speed=f"{result:.2f}")
                elif isinstance(result, float):
                    note = _("Graphics chip: {speed}× the processor speed. Keeping the processor.",
                             speed=f"{result:.2f}")
                else:
                    note = (refusal_text() if result == "offline" else
                            _("The graphics test failed. Try again or use the processor."))
                self._engine_deep_statuses.pop("whisper_cpp", None)
                self._sync_engine_sections()
                if self._selected_backend() == "whisper_cpp":
                    if isinstance(result, float):
                        self._whisper_cpp_btn.grid_remove()
                    self._graphics_note.configure(text=note)
                    self._show(self._engine_combo)
                else:
                    notify(self, note)
                return
            progress.after(100, poll)

        start(check_folder=True)
        progress.after(100, poll)

    def _sync_vad_controls_state(self) -> None:
        """Grey out the three VAD sliders while VAD itself is off.

        Same reasoning as _sync_denoise_level_state: a live control under
        an unchecked toggle reads as "this applies", which is exactly the
        confusion this is trying to avoid. Never raises: it runs from a Tk
        callback, where an exception surfaces as a cryptic background-error
        dialog.
        """
        try:
            on = bool(self._vad_enabled.get())
            state = "normal" if on else "disabled"
            for row_label, scale, echo_label in self._vad_control_rows:
                row_label.configure(state=state)
                scale.state(["!disabled"] if on else ["disabled"])
                echo_label.configure(state=state)
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync VAD controls state", exc_info=True)

    def _apply_noisy_audio_preset(self) -> None:
        """One click for non-studio audio — see core.config.NOISY_AUDIO_PRESET
        for the reasoning behind each value. Deliberately leaves Demucs
        alone (see the button's own help_icon)."""
        preset = NOISY_AUDIO_PRESET
        self._vad_enabled.set(bool(preset["vad_enabled"]))
        self._vad_threshold.set(float(preset["vad_threshold"]))
        self._denoise_enabled.set(bool(preset["denoise_enabled"]))
        self._denoise_level.set(str(preset["denoise_level"]))
        self._hallucination_detect.set(bool(preset["hallucination_detect_enabled"]))
        self._sync_vad_controls_state()
        self._sync_denoise_level_state()
        self.app.log(for_details(
            "Applied the noisy-audio preset: VAD threshold raised, denoise "
            "set to 'medium', hallucination flagging on."
        ))

    def _on_denoise_level_changed(self, *_args: object) -> None:
        """Show the label of the stored strength whenever it changes (a preset
        or "Restore transcription defaults" sets the stored value)."""
        value = self._denoise_level.get()
        self._denoise_level_display.set(_denoise_level_labels().get(value, value))

    def _on_denoise_level_selected(self) -> None:
        """The strength picker changed: store the value of the picked label."""
        self._denoise_level.set(_denoise_level_value(self._denoise_level_display.get()))

    def _sync_denoise_level_state(self) -> None:
        """Grey out the strength picker while denoise is off.

        A live control under an unchecked toggle reads as "this applies",
        which is exactly the confusion the measurement-first design is
        trying to avoid. Never raises: it runs from a Tk callback, where
        an exception surfaces as a cryptic background-error dialog.
        """
        try:
            on = bool(self._denoise_enabled.get())
            self._denoise_level_combo.configure(
                state=("readonly" if on else "disabled")
            )
            self._denoise_level_label.configure(
                state=("normal" if on else "disabled")
            )
        except Exception:  # noqa: BLE001
            logger.debug("Could not sync denoise level state", exc_info=True)

    def _install_ai_model(self) -> None:
        """Open the install window; when it is done, the tick and the note show it."""
        from app.dialogs.ai_install import AIInstallDialog

        def ready() -> None:
            from app.dialogs.transcript_viewer import refresh_ai_status

            refresh_ai_status(self.app)
            if self.winfo_exists():
                self._ai_enabled.set(True)
                self._install_ai_note.set(self._ai_model_note())

        AIInstallDialog(self, self.app, on_ready=ready)

    @staticmethod
    def _ai_model_note() -> str:
        """Beside "Install AI model": what is on this computer ("" while nothing is)."""
        from core import llm as _llm

        model = _llm.installed_model()
        return _("Downloaded: {name}", name=model.label) if model is not None else ""

    def _tinyasr_files(self, remove: bool, kirinki: bool = False) -> None:
        from tkinter import messagebox

        stored = self._kirinki_language if kirinki else self._tiny_language
        assert stored is not None
        language = stored.get()
        if remove:
            from core.backends.tinyasr import same_model, size_mb

            labels = tinyasr_labels()
            codes = list(KIRINKI_MODELS) if kirinki else same_model(language)
            what = " · ".join((KIRINKI_LABEL if kirinki else "TinyASR · Telegram",
                               ", ".join(labels[code] for code in codes),
                               "133 MB" if kirinki else f"{size_mb(language)} MB"))
            if not messagebox.askyesno(_("Remove"), what, default="no", parent=self):
                return

        def refresh() -> None:
            self.app._refresh_engine_selector()
            if self.winfo_exists():
                self._recheck_tinyasr(kirinki)

        tinyasr_files(self.app, language, refresh, remove=remove, kirinki=kirinki)

    def _download_whisper_cpp_model(self) -> None:
        """Kick off the whisper.cpp model download in a daemon thread.

        The model goes into the selected model folder. The download is a single HTTPS
        request to the project's HuggingFace mirror (no auth needed).
        We surface progress + final status via the App's log() so the
        user can leave the dialog open while it runs.
        """
        try:
            from core.backends import whisper_cpp as _wc
        except Exception as e:  # noqa: BLE001
            self.app.log(for_person(_("Unavailable: {reason}", reason="whisper.cpp"), problem=True,
                                    detail=f"whisper.cpp backend unavailable: {e}"))
            return

        def _refresh() -> None:
            if self.winfo_exists():
                self._engine_deep_statuses.pop("whisper_cpp", None)
                self._refresh_engine_combo_values()
                if self._selected_backend() == "whisper_cpp":
                    self._refresh_engine_warning()
                    self._probe_selected_engine()
            elif not getattr(self.app, "_closing", False):
                self.app._refresh_engine_selector()

        hub = str(self.app.app_config.get("hub_folder") or "")
        dest = _wc.model_dir(hub) / _wc.DEFAULT_MODEL_NAME

        def _worker() -> None:
            try:
                self.app.log_threadsafe(for_person(
                    _("Downloading…"), detail="Downloading whisper.cpp model (~1.1 GB)…"))
                path = _wc.download_default_model(dest=dest, log=self.app.log_threadsafe)
                self.app.log_threadsafe(for_person(
                    _("Downloaded: {name}", name="whisper.cpp"), detail=f"whisper.cpp model ready at {path}"))
            except Exception as e:  # noqa: BLE001
                logger.exception("whisper.cpp model download failed")
                self.app.log_threadsafe(f"whisper.cpp model download failed: {e}")
            else:
                self.app.post_to_main(_refresh)

        _start_model_job(_worker, "whispercpp-model-download")

    def _prepare_nvidia_asr_model(self) -> None:
        """Install deps + download the NVIDIA Parakeet model ahead of time.

        Mirrors :meth:`_download_whisper_cpp_model`: this backend installs
        transformers/torch/librosa and fetches the model from the Hugging
        Face Hub lazily, on the first ``load()`` call. Running that here, in
        a daemon thread, lets the user pre-fetch everything from Advanced
        settings instead of discovering the wait mid-transcription.
        """
        # Snapshot the field on the Tk thread without committing the edit.
        options = self.app.app_config.copy()
        options["nvidia_asr_model_id"] = self._nvidia_model_id.get().strip()

        def _worker() -> None:
            try:
                self.app.log_threadsafe(
                    "Preparing NVIDIA Parakeet (installing transformers/torch/"
                    "librosa, then downloading the model)…"
                )
                from core.backends.nvidia_asr import NvidiaAsrBackend

                backend = NvidiaAsrBackend(config=options)
                if backend.load(status_cb=self.app.log_threadsafe):
                    self.app.log_threadsafe(for_person(
                        _("Downloaded: {name}", name="NVIDIA Parakeet"), detail="NVIDIA Parakeet is ready."))
                else:
                    self.app.log_threadsafe(
                        f"NVIDIA Parakeet preparation failed: {backend.get_error()}"
                    )
            except Exception as e:  # noqa: BLE001
                logger.exception("NVIDIA Parakeet preparation failed")
                self.app.log_threadsafe(f"NVIDIA Parakeet preparation failed: {e}")

        _start_model_job(_worker, "nvidia-asr-model-prepare")

    def _test_cloud_key(self) -> None:
        """Validate the pasted Google API key on a DAEMON thread.

        The check is a tiny ``models.list`` HTTPS request — it must
        never block the UI thread, and its result is posted back to the
        Tk main thread via ``app.post_to_main`` before touching the
        result StringVar (off-thread widget writes raise on 3.14).
        """
        key = self._cloud_api_key.get().strip()
        model = self._cloud_model.get().strip() or "gemini-3.5-flash"
        if not key:
            self._cloud_test_result.set(_("Paste an API key first."))
            return
        self._cloud_test_result.set(_("Testing key…"))

        def _set_result(msg: str) -> None:
            try:
                self._cloud_test_result.set(msg)
            except Exception:  # noqa: BLE001
                pass

        def _worker() -> None:
            try:
                from core.backends.cloud_stt import CloudSttBackend
                backend = CloudSttBackend(
                    config={"cloud_stt_api_key": key, "cloud_stt_model": model}
                )
                backend.load()
                ok, msg = backend.ping_key()
                # ``msg`` comes from the backend (core/), not translated here.
                english = ("OK — " if ok else "FAILED — ") + msg
                text = (_("OK — {message}", message=msg) if ok
                        else _("FAILED — {message}", message=shown_error(msg)))
            except Exception as e:  # noqa: BLE001
                english = f"FAILED — Key check failed: {e}"
                text = _("FAILED — Key check failed: {error}", error=e)
            self.app.post_to_main(lambda: _set_result(text))
            self.app.log_threadsafe(for_details(f"Cloud STT key test: {english}"))  # shown beside the button

        from core._threads import safe_thread
        safe_thread(_worker, name="cloud-stt-key-test")

    def _open_billing_console(self) -> None:
        """Open Google's billing console in the default browser."""
        self._open_url("https://console.cloud.google.com/billing")

    def _open_url(self, url: str) -> None:
        """Open ``url`` in the default browser; never raises."""
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception as e:  # noqa: BLE001
            self.app.log(f"Could not open link: {e}")

    # -- Google Cloud Speech-to-Text (service-account) handlers -----------

    def _gcloud_path_display(self) -> str:
        """The path text shown next to 'Browse...'.

        Falls back to announcing the build-bundled key so the user can see a
        key is loaded even when they have not picked their own JSON file.
        """
        path = (self._gcloud_credentials.get() or "").strip()
        if path:
            return path
        try:
            from core.backends.availability import bundled_gcloud_key_path

            if bundled_gcloud_key_path():
                return _("✓ Using the built-in Google Cloud key (loaded)")
        except Exception:  # noqa: BLE001
            pass
        return _("(none selected)")

    def _browse_gcloud_credentials(self) -> None:
        """Pick the downloaded service-account JSON file."""
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self,
            title=_("Pick your Google Cloud service-account JSON key file"),
            filetypes=[(_("JSON key file"), "*.json"), (_("All files"), "*.*")],
        )
        if path:
            self._gcloud_credentials.set(path)
            self._gcloud_path_label.config(text=self._gcloud_path_display())

    def _refresh_gcloud_dynamic(self) -> None:
        """Enable/disable the bucket entry based on the batch-mode checkbox."""
        try:
            state = "normal" if self._gcloud_batch_mode.get() else "disabled"
            self._gcloud_bucket_entry.config(state=state)
        except tk.TclError:
            pass

    def _refresh_gcloud_usage(self) -> None:
        """Recompute the live 'minutes used / estimated cost' label.

        Reads the LOCAL monthly counter from config and asks the pure
        formatter (in the backend module) for the display string. The
        formatter resets the shown minutes to 0 when the stored month is
        not the current month (the free tier resets monthly).
        """
        try:
            from core.backends import google_cloud_stt as _g
        except Exception as e:  # noqa: BLE001
            self._gcloud_usage_text.set(_("Usage unavailable: {error}", error=e))
            return
        cfg = self.app.app_config
        sync_from_disk(cfg)  # the worker's counter, not the launch-time copy
        used = float(cfg.get("gcloud_stt_minutes_used") or 0.0)
        month_stored = str(cfg.get("gcloud_stt_minutes_month") or "")
        cap = int(cfg.get("gcloud_stt_free_minutes_cap") or 60)
        text = _g.format_usage(
            used, month_stored, _g.month_marker(), cap,
            standard_minutes=cfg.get("gcloud_stt_standard_minutes", 0.0),
            batch_minutes=cfg.get("gcloud_stt_batch_minutes", 0.0),
        )
        self._gcloud_usage_text.set(text)

    def _show_gcloud_help(self) -> None:
        """Open a step-by-step help dialog with clickable console links."""
        top = tk.Toplevel(self)
        top.title(_("How to get a Google Cloud service-account JSON file"))
        top.transient(self)
        top.resizable(True, True)
        frame = ttk.Frame(top, padding=14)
        frame.pack(fill="both", expand=True)

        ttk.Label(
            frame,
            text=(
                _("Follow these steps once. The links open the exact Google "
                "Cloud console pages (screenshots are not embedded).")
            ),
            wraplength=px(620),
            justify="left",
        ).pack(anchor="w", pady=(0, 10))

        for text, url in _GCLOUD_HELP_STEPS:
            row = ttk.Frame(frame)
            row.pack(fill="x", anchor="w", pady=2)
            ttk.Label(
                row, text=translate(text), wraplength=px(620), justify="left",
            ).pack(anchor="w")
            if url:
                link = ttk.Label(
                    row, text=url, foreground=tokens.themed(tokens.LINK), cursor="hand2",
                    wraplength=px(620), justify="left",
                )
                link.pack(anchor="w", padx=(16, 0))
                link.bind("<Button-1>", lambda _e, u=url: self._open_url(u))

        guide = ttk.Label(
            frame,
            text=_("Official guide: {url}", url=_GCLOUD_OFFICIAL_GUIDE),
            foreground=tokens.themed(tokens.LINK),
            cursor="hand2",
            wraplength=px(620),
            justify="left",
        )
        guide.pack(anchor="w", pady=(12, 0))
        guide.bind(
            "<Button-1>", lambda _e: self._open_url(_GCLOUD_OFFICIAL_GUIDE)
        )

        ttk.Button(frame, text=_("Close"), command=top.destroy).pack(
            anchor="e", pady=(14, 0)
        )
        place_over(top, self)
        top.update_idletasks()
        # Grab hand-over as in _show_model_info: closing this help window
        # must leave Advanced modal again.
        take_grab_over(self, top)

    def _test_gcloud_connection(self) -> None:
        """Validate the service account on a DAEMON thread (never blocks UI).

        Load the backend to validate settings and install its libraries as
        needed, then build the v2 SpeechClient to check the credentials
        without spending a recognize call.

        The result is marshalled back to the Tk main thread via
        ``app.post_to_main`` before touching the result StringVar — never
        touch Tk from the worker thread.
        """
        path = (self._gcloud_credentials.get() or "").strip()
        batch = bool(self._gcloud_batch_mode.get())
        bucket = (self._gcloud_bucket.get() or "").strip()
        using_bundled = False
        if not path:
            from core.backends.google_cloud_stt import bundled_credentials_path
            path = bundled_credentials_path()
            if not path:
                self._gcloud_test_result.set(
                    _("Pick your service-account JSON file first (Browse...).")
                )
                return
            using_bundled = True
        self._gcloud_test_result.set(
            _("Testing connection (using the build-bundled key)...")
            if using_bundled else _("Testing connection...")
        )

        def _set_result(msg: str) -> None:
            try:
                self._gcloud_test_result.set(msg)
            except Exception:  # noqa: BLE001
                pass

        def _status(msg: str) -> None:
            self.app.post_to_main(lambda: _set_result(msg))

        def _worker() -> None:
            installing = False

            def _progress(event: dict[str, Any]) -> None:
                nonlocal installing
                if event.get("phase") == "installing":
                    installing = True
                    _status(_("Installing Google Cloud libraries (one-time)..."))

            try:
                from core.backends import google_cloud_stt as _g
                config = {
                    "gcloud_stt_credentials_json": path,
                    "gcloud_stt_batch_mode": batch,
                    "gcloud_stt_bucket": bucket,
                    "gcloud_stt_model": (
                        self.app.app_config.get("gcloud_stt_model") or "chirp_2"
                    ),
                    "gcloud_stt_location": (
                        self.app.app_config.get("gcloud_stt_location")
                        or "us-central1"
                    ),
                }
                backend = _g.GoogleCloudSttBackend(config=config)
                if not backend.load(status_cb=self.app.log_threadsafe, progress_cb=_progress):
                    if installing:
                        _status(
                            refusal_text()
                            if offline.is_offline() else
                            _("FAILED — could not install the Google Cloud "
                              "libraries. Check your internet connection and retry.")
                        )
                    else:
                        _status(_("FAILED — {message}", message=shown_error(backend.get_error() or "") or _("unknown error")))
                    return
                # Building the client proves the JSON authenticates and the
                # Speech-to-Text client can initialise (no audio spent).
                try:
                    backend._build_client()  # noqa: SLF001 — intentional probe
                except Exception as e:  # noqa: BLE001
                    _status(_("FAILED — {message}", message=shown_error(e)))
                    return
                _status(
                    _("OK — the build-bundled service account works. The "
                      "Speech-to-Text client initialised — you can transcribe "
                      "with this backend.")
                    if using_bundled else
                    _("OK — service account accepted. The Speech-to-Text "
                      "client initialised — you can transcribe with this "
                      "backend.")
                )
            except Exception as e:  # noqa: BLE001
                logger.exception("Google Cloud STT connection test failed")
                _status(_("FAILED — connection test error: {error}", error=e))

        from core._threads import safe_thread
        safe_thread(_worker, name="gcloud-stt-connection-test")
