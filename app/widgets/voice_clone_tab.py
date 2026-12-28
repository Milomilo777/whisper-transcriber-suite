"""The Clone Your Voice / Text to Voice tab.

Kokoro (``core.tts_kokoro``) and tiny-ava (``core.tts_tinyava``)
speak typed text in ready-made voices; OmniVoice
(``core.voice_clone``) clones a voice from a few short recordings,
designs one from attributes, or picks one itself. Off by default (see ``core.hub.voice_clone_tab_enabled``);
its speech model downloads on demand the first time "Generate" is
actually used, never at tab-build time.

Kept out of ``tabs.py`` and modeled after ``live_tab.py``'s contract:
``build_voice_clone_tab(app, parent)`` assigns its widgets and vars onto
the ``App`` instance. Threading follows the same shape as the Live tab:
Start/Generate do subprocess work (spawning a worker, loading a ~2GB
model) so they run off the Tk thread; results come back through
``app.post_to_main``.

OmniVoice on a CPU takes many times the length of the speech it makes, so
Generate first plans the job (``core.tts_plan``): a long text gets a
confirm step with the time range on this computer, the speech length, the
file size and a free-disk check before anything runs, and the status label
always shows a concrete time estimate, never a bare "please wait".

A text longer than one piece is spoken piece by piece (``core.tts_job``):
every finished piece is kept on disk, the status shows the time left from
the speed measured so far, and Cancel, a crash or a power cut lose at most
the piece in progress. The next Generate with the same text, voice and speed
offers to continue the unfinished job.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
import time
import uuid
import wave
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from app import rtl_layout
from app.domain.log_line import for_person
from app.dpi import px
from app.i18n import N_, _, display, ngettext, pgettext, translate
from app.offline_text import refusal_text, shown_error
from app.theme import script_fonts
from app.widgets.error_dialog import show_error
from app.widgets.platform import open_async
from app.widgets.tabs import translated_choice_var
from app.widgets.tooltip import section_labelframe
from app.theme import tokens
from app.theme.bidi_display import ltr_base
from core import offline

logger = logging.getLogger(__name__)

_SAMPLE_SECONDS = 6


@dataclass
class VoiceCompletion:
    """A single handoff that must unlock the tab or advance to its next step."""

    callback: Callable[[], None]

    def __call__(self) -> None:
        self.callback()


def _post_result(app: Any, callback: Callable[[], None]) -> None:
    app.post_to_main(VoiceCompletion(callback))

# Always visible on the tab: the rules replace the old one-time
# confirmation dialog, and consent is the per-voice tick below.
_RULES_TEXT = N_(
    "AI-generated audio. Clone only your own voice, or a voice whose speaker "
    "has given you clear permission. Do not impersonate anyone, and do not "
    "make misleading audio of real people."
)
_CONSENT_TICK_TEXT = N_("I have the speaker's permission to clone this voice (or it is my own)")

# Shown when the OmniVoice install actually starts (the first Generate).
_OMNI_INSTALL_STATUS = N_(
    "Downloading OmniVoice (about 2 GB, one time; needs internet, a few "
    "minutes to over an hour depending on the connection). After that it "
    "runs offline..."
)

_KOKORO_DOWNLOAD_LINE = N_("The Kokoro voice model downloads first (about 350 MB, one time).")
_OMNI_DOWNLOAD_LINE = N_("OmniVoice downloads first (about 2 GB, one time).")

# The model picker shows translated labels and the config stores stable keys.
_ENGINE_KOKORO = N_("Ready-made voices in 9 languages (fast)")
_ENGINE_OMNI = N_("Copy a voice, or design one (slow)")
_ENGINE_TINYAVA = N_("Persian and English voices (fast)")

_MODE_CLONE = "clone"
_MODE_DESIGN = "design"
_MODE_AUTO = "auto"

# Voice-design attributes: the model takes the English value (core.voice_clone.DESIGN_*),
# the picker shows the label. A value missing here is shown capitalised, in English.
_DESIGN_LABELS = {
    "male": N_("Male"),
    "female": N_("Female"),
    "child": N_("Child"),
    "teenager": N_("Teenager"),
    "young adult": N_("Young adult"),
    "middle-aged": N_("Middle-aged"),
    "elderly": N_("Elderly"),
    "very low pitch": N_("Very low pitch"),
    "low pitch": N_("Low pitch"),
    "moderate pitch": N_("Moderate pitch"),
    "high pitch": N_("High pitch"),
    "very high pitch": N_("Very high pitch"),
    "american accent": N_("American accent"),
    "british accent": N_("British accent"),
    "australian accent": N_("Australian accent"),
    "canadian accent": N_("Canadian accent"),
    "indian accent": N_("Indian accent"),
    "chinese accent": N_("Chinese accent"),
    "korean accent": N_("Korean accent"),
    "japanese accent": N_("Japanese accent"),
    "portuguese accent": N_("Portuguese accent"),
    "russian accent": N_("Russian accent"),
}


def _any_label() -> str:
    """The "no preference" entry of each voice-design picker."""
    return pgettext("voice design", "Any")


def _auto_lang_label() -> str:
    """The language picker's first entry: OmniVoice detects the language itself."""
    return _("Auto-detect")


def _design_label(value: str) -> str:
    """What the design picker shows for the model's attribute ``value``."""
    label = _DESIGN_LABELS.get(value)
    return translate(label) if label is not None else value[:1].upper() + value[1:]


def _engine_labels() -> dict[str, str]:
    """Stored keys mapped to the displayed labels, in picker order."""
    return {"kokoro": translate(_ENGINE_KOKORO), "omnivoice": translate(_ENGINE_OMNI),
            "tinyava": translate(_ENGINE_TINYAVA)}


def _preset_engine(engine: str):
    """Ready-made voices share the preview, planning and generation path."""
    if engine == "tinyava":
        from core import tts_tinyava
        return tts_tinyava
    from core import tts_kokoro
    return tts_kokoro


def _tinyava_notice() -> str:
    from core import tts_tinyava
    return _("{model} model: {size} download on first use", model="tiny-ava",
             size=_("about {size} MB", size=tts_tinyava.APPROX_DOWNLOAD_MB))


def _language_labels() -> dict[str, str]:
    """The language picker: stored value ("" = auto-detect, else the English name of
    ``SUBTITLE_LANGUAGES``) -> label shown, in order."""
    from app.domain.languages import SUBTITLE_LANGUAGES as _LANGS
    from app.domain.languages import subtitle_language_label

    labels = {"": _auto_lang_label()}
    labels.update((n, subtitle_language_label(n)) for n, c in _LANGS if c)
    return labels

_PREVIEW_TEXT = {
    "Persian": "سلام، صبح به خیر! از دیدن شما خیلی خوشحالم.",
    "US English": "Hello! This is how I sound. I can read any text you type.",
    "UK English": "Hello! This is how I sound. I can read any text you type.",
    "Spanish": "¡Hola! Así es como sueno. Puedo leer cualquier texto.",
    "French": "Bonjour ! Voici ma voix. Je peux lire n'importe quel texte.",
    "Hindi": "नमस्ते! मेरी आवाज़ ऐसी है।",
    "Italian": "Ciao! Questa è la mia voce. Posso leggere qualsiasi testo.",
    "Japanese": "こんにちは。これが私の声です。",
    "Portuguese": "Olá! Esta é a minha voz. Posso ler qualquer texto.",
    "Chinese": "你好！这就是我的声音。",
}


@dataclass
class _JobPlan:
    """One Generate press, planned before it starts (see ``core.tts_plan``)."""
    engine: str
    text: str
    speed: float
    device: str
    version: str
    hardware: str
    installed: bool        # model / package already on disk
    calibration: Any       # core.tts_plan.Calibration | None
    estimate: Any          # core.tts_plan.Estimate
    disk: Any              # core.tts_plan.DiskCheck
    measure_failed: bool = False
    #: Voice settings that identify a piece-by-piece job (None: one pass).
    voice: "dict[str, Any] | None" = None
    job: Any = None        # core.tts_job.Job | None
    resume_done: int = 0   # pieces an earlier run of this job finished
    #: The voice controls as they were at Generate (voice, mode, clips,
    #: language, design, consent): the job is spoken with these, whatever
    #: the controls show by the time Start is pressed.
    settings: "dict[str, Any] | None" = None
    reference_hashes: tuple[str, ...] = ()
    restart_clone: bool = False


def _sweep_scratch_dirs() -> None:
    from core.voice_clone import sweep_old_session_dirs
    sweep_old_session_dirs()


def _start_sweep() -> None:
    """The sweep deletes whole folders (up to gigabytes): never on the Tk thread."""
    from core._threads import safe_thread
    safe_thread(_sweep_scratch_dirs, name="voice-clone-sweep")


def _combo(parent: Any, var: Any, values: "list[str]", width: int = 22) -> ttk.Combobox:
    return ttk.Combobox(parent, textvariable=var, values=values, state="readonly", width=width)


def build_voice_clone_tab(app: Any, parent: Any) -> None:
    """Construct the Clone Your Voice / Text to Voice tab onto ``parent``: the text, the voice
    with its Preview, then Generate; Play and Save come with the first result.

    Layout follows the reference UIs of the
    Kokoro-82M demo (voice picker + speed + one Generate button) and
    OmniVoice's own demo (Voice Clone / Voice Design / Auto modes, design
    attributes as dropdowns, language + speed) -- so the controls look
    like what users of those models already know.
    """
    from core import tts_plan
    from core import voice_clone as _vc

    app.vc_samples = []
    app.vc_worker = None
    app.vc_last_output = None
    app.vc_last_output_sha256 = None
    app.vc_recorder = None
    app.vc_recording_stopping = False
    app.vc_cancel_event = None
    app.vc_recording_after_id = None
    app.vc_status_var = tk.StringVar(value=_("Idle."))
    cfg = app.app_config.setdefault("voice_clone", {})
    # The *_value_var variables keep stable values ("kokoro", an English language name); the
    # pickers show translated labels through translated_choice_var.
    engines = _engine_labels()
    saved = str(cfg.get("engine"))
    app.vc_engine_value_var = tk.StringVar(value=saved if saved in engines else "kokoro")
    app.vc_engine_var = translated_choice_var(parent, app.vc_engine_value_var, engines)
    app.vc_mode_var = tk.StringVar(value=cfg.get("mode") or _MODE_CLONE)
    app.vc_voice_var = tk.StringVar()
    app.vc_voice_engine = None
    app.vc_voice_chosen = False
    app.vc_gender_var = tk.StringVar(value=_any_label())
    app.vc_age_var = tk.StringVar(value=_any_label())
    app.vc_pitch_var = tk.StringVar(value=_any_label())
    app.vc_accent_var = tk.StringVar(value=_any_label())
    app.vc_whisper_var = tk.BooleanVar(value=False)
    app.vc_lang_value_var = tk.StringVar(value="")
    app.vc_lang_var = translated_choice_var(parent, app.vc_lang_value_var, _language_labels())
    app.vc_speed_var = tk.DoubleVar(value=1.0)
    app.vc_count_var = tk.StringVar(value="")
    # Never restored from the config: every session (and every change of
    # the reference clips) starts unticked.
    app.vc_consent_var = tk.BooleanVar(value=False)
    app.vc_busy = False
    app.vc_plan = None
    app.vc_planning = False
    app.vc_confirm_open = False
    app.vc_measuring = False
    app.vc_confirm_var = tk.StringVar(value="")

    # Best-effort sweep of aged-out scratch dirs from earlier sessions.
    app.after(2000, _start_sweep)

    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(0, weight=1)

    # ── Text ───────────────────────────────────────────────────────────
    txt = section_labelframe(
        parent, _("Text to speak"),
        _("Up to {count} characters (about 90 minutes of "
          "speech; Advanced settings can lift the limit). Before a long text "
          "starts, the tab shows how long it takes on this computer, how big "
          "the file gets and whether the disk has room. A long text is spoken "
          "piece by piece and joined into one audio file at the end: Cancel "
          "keeps the finished pieces, and pressing Generate again with the same "
          "text and voice continues the job.", count=f"{tts_plan.MAX_TEXT_CHARS:,}"),
    )
    txt.grid(row=0, column=0, sticky="nsew", padx=15, pady=(15, 6))
    txt.columnconfigure(0, weight=1)
    txt.rowconfigure(0, weight=1)
    app.vc_text = tk.Text(txt, wrap="word", height=6, undo=True)
    script_fonts.use_text_font(app.vc_text)
    app.vc_text.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=(8, 4))
    bar = ttk.Scrollbar(txt, orient="vertical", command=app.vc_text.yview)
    bar.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=(8, 4))
    app.vc_text.configure(yscrollcommand=bar.set)
    app.vc_text.bind("<<Modified>>", lambda _e: _on_text_modified(app))
    app.vc_text.bind("<<Selection>>", lambda _e: _sync_preview(app))

    opts = ttk.Frame(txt)
    opts.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 8))
    # Only OmniVoice takes a language: _sync_engine shows the picker with it.
    app.vc_lang_cell = ttk.Frame(opts)
    ttk.Label(app.vc_lang_cell, text=_("Language:")).pack(side="left")
    app.vc_lang_combo = _combo(app.vc_lang_cell, app.vc_lang_var, list(_language_labels().values()),
                               max(18, len(_auto_lang_label()) + 1))
    app.vc_lang_combo.pack(side="left", padx=(6, 18))
    # The language picks the font of Han lines: retag when it changes, not only on the next edit.
    # The trace sits on the stored value: Tcl runs the newest trace first, so one on the shown
    # label would read the value before translated_choice_var has copied it.
    app.vc_lang_value_var.trace_add("write", lambda *_a: _retag_text(app))
    app.vc_speed_title = ttk.Label(opts, text=_("Speed:"))
    app.vc_speed_title.pack(side="left")
    app.vc_speed_scale = ttk.Scale(
        opts, from_=0.5, to=2.0, variable=app.vc_speed_var, length=px(140),
        command=lambda _v: app.vc_speed_label.configure(
            text=_speed_text(app.vc_speed_var.get())))
    app.vc_speed_scale.pack(side="left", padx=6)
    app.vc_speed_label = ttk.Label(opts, text=_speed_text(1.0), width=6)
    app.vc_speed_label.pack(side="left")
    ttk.Label(opts, textvariable=app.vc_count_var, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(side="right")

    # ── Voice ───────────────────────────────────────────────────────────
    voice = ttk.LabelFrame(parent, text=_("Voice"), padding=2)  # keeps its border free of the frames inside
    voice.grid(row=1, column=0, sticky="ew", padx=15, pady=(0, 6))
    voice.columnconfigure(0, weight=1)

    # The choice is worded by what it does; the line below names the model, its size and licence.
    kind = ttk.Frame(voice)
    kind.grid(row=0, column=0, sticky="ew")
    kind.columnconfigure(1, weight=1)
    kind_label = ttk.Label(kind, text=_("Kind of voice:"))
    kind_label.grid(row=0, column=0, sticky="e", padx=8, pady=(6, 2))
    app.vc_engine_combo = _combo(kind, app.vc_engine_var, list(engines.values()), 44)
    app.vc_engine_combo.grid(row=0, column=1, sticky="w", padx=(0, 6), pady=(6, 2))
    app.vc_engine_combo.bind("<<ComboboxSelected>>", lambda _e: _choice_changed(app))
    app.vc_engine_state = ttk.Label(kind, foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(700))
    app.vc_engine_state.grid(row=1, column=1, columnspan=2, sticky="w", pady=(0, 4))
    import webbrowser
    app.vc_tinyava_credit = ttk.Button(
        kind, text=_("Powered by tiny-ava (Mehdi Allahyari / OncillaAI)"),
        command=lambda: webbrowser.open("https://huggingface.co/mehdi-hf/tiny-ava"))

    # Kokoro and tiny-ava: ready-made voices.
    app.vc_kokoro_frame = ttk.Frame(voice)
    app.vc_kokoro_frame.columnconfigure(0, minsize=kind_label.winfo_reqwidth() + 16)  # one left edge
    app.vc_kokoro_frame.columnconfigure(3, weight=1)
    ttk.Label(app.vc_kokoro_frame, text=_("Voice:")).grid(
        row=0, column=0, sticky="e", padx=8, pady=6)
    app.vc_voice_combo = _combo(app.vc_kokoro_frame, app.vc_voice_var, [], 44)
    app.vc_voice_combo.grid(row=0, column=1, sticky="w", padx=(0, 6), pady=6)
    app.vc_voice_combo.bind("<<ComboboxSelected>>", lambda _e: _voice_chosen(app))
    app.vc_preview_btn = ttk.Button(
        app.vc_kokoro_frame, text=_("▶ Preview"), command=lambda: _preview(app))
    app.vc_preview_btn.grid(row=0, column=2, sticky="w", padx=(0, 8), pady=6)

    # OmniVoice: mode switch + one panel per mode.
    app.vc_omni_frame = ttk.Frame(voice)
    app.vc_omni_frame.columnconfigure(0, weight=1)
    modes = ttk.Frame(app.vc_omni_frame)
    modes.grid(row=0, column=0, sticky="w", padx=8, pady=(6, 2))
    app.vc_mode_radios = []
    for text, value in ((_("Clone my voice / a recording"), _MODE_CLONE),
                        (_("Design a voice"), _MODE_DESIGN),
                        (_("Let the model choose"), _MODE_AUTO)):
        radio = ttk.Radiobutton(modes, text=text, value=value, variable=app.vc_mode_var,
                                command=lambda: _choice_changed(app))
        radio.pack(side="left", padx=(0, 16))
        app.vc_mode_radios.append(radio)

    app.vc_clone_frame = ttk.Frame(app.vc_omni_frame)
    app.vc_clone_frame.columnconfigure(0, weight=1)
    app.vc_samples_listbox = tk.Listbox(app.vc_clone_frame, height=3)
    app.vc_samples_listbox.grid(row=0, column=0, sticky="ew", padx=8, pady=(4, 4))
    ref_btns = ttk.Frame(app.vc_clone_frame)
    ref_btns.grid(row=1, column=0, sticky="w", padx=8, pady=(0, 6))
    app.vc_record_btn = ttk.Button(
        ref_btns, text=_("● Record sample ({seconds}s)", seconds=_SAMPLE_SECONDS),
        command=lambda: _record_sample(app),
    )
    app.vc_record_btn.pack(side="left")
    app.vc_load_btn = ttk.Button(ref_btns, text=_("Load audio file..."),
                                 command=lambda: _load_sample(app))
    app.vc_load_btn.pack(side="left", padx=(8, 0))
    app.vc_remove_btn = ttk.Button(ref_btns, text=_("Remove selected"),
                                   command=lambda: _remove_sample(app))
    app.vc_remove_btn.pack(side="left", padx=(8, 0))
    app.vc_consent_check = ttk.Checkbutton(
        app.vc_clone_frame, text=translate(_CONSENT_TICK_TEXT), variable=app.vc_consent_var,
        command=lambda: _sync_generate_state(app))
    app.vc_consent_check.grid(row=2, column=0, sticky="w", padx=8, pady=(0, 6))
    app.vc_gap_label = ttk.Label(
        app.vc_clone_frame, text=_("Some audio may be missing from this recording."),
        foreground=tokens.themed(tokens.WARNING_TEXT), wraplength=px(520),
    )

    app.vc_design_frame = ttk.Frame(app.vc_omni_frame)
    app.vc_design_frame.columnconfigure((0, 1, 2, 3), weight=1)
    app.vc_design_widgets = []
    for col, (label, var, values) in enumerate((
        (_("Gender"), app.vc_gender_var, _vc.DESIGN_GENDERS),
        (_("Age"), app.vc_age_var, _vc.DESIGN_AGES),
        (_("Pitch"), app.vc_pitch_var, _vc.DESIGN_PITCHES),
        (_("Accent (English)"), app.vc_accent_var, _vc.DESIGN_ACCENTS),
    )):
        ttk.Label(app.vc_design_frame, text=label).grid(row=0, column=col, sticky="w", padx=8)
        combo = _combo(app.vc_design_frame, var,
                       [_any_label()] + [_design_label(v) for v in values], 17)
        combo.grid(row=1, column=col, sticky="w", padx=8, pady=(0, 6))
        app.vc_design_widgets.append(combo)
    whisper = ttk.Checkbutton(app.vc_design_frame, text=pgettext("voice style", "Whisper"),
                              variable=app.vc_whisper_var)
    whisper.grid(row=1, column=4, sticky="w", padx=8, pady=(0, 6))
    app.vc_design_widgets.append(whisper)

    app.vc_auto_label = ttk.Label(
        app.vc_omni_frame, foreground=tokens.themed(tokens.TEXT_MUTED),
        text=_("OmniVoice picks a natural voice by itself -- no recording needed."))

    app.vc_recommendation_frame = ttk.Frame(voice)
    app.vc_recommendation_frame.columnconfigure(0, weight=1)
    app.vc_recommendation_frame.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 6))
    app.vc_recommendation_title = ttk.Label(
        app.vc_recommendation_frame, wraplength=px(760),
        text=_("First choice for Persian: Chatterbox Farsi, trained specifically for Persian speech."))
    app.vc_recommendation_title.grid(row=0, column=0, sticky="w")
    app.vc_recommendation_details = ttk.Label(
        app.vc_recommendation_frame, wraplength=px(760),
        text=_("Non-commercial only; accept the Hugging Face license before downloading. "
               "Keep the watermark; public attribution: Powered by OncillaAI Chatterbox Farsi. "
               "NVIDIA GPU recommended; CPU support is unverified and Apple MPS quality is lower. "
               "External model recommendation; Generate uses the engine selected above."))
    app.vc_recommendation_details.grid(row=1, column=0, sticky="w", pady=(2, 2))
    app.vc_recommendation_link = ttk.Button(
        app.vc_recommendation_frame, text=_("Model and license"),
        command=_open_persian_voice_model)
    app.vc_recommendation_link.grid(row=2, column=0, sticky="w")
    _sync_voice_recommendation(app)
    app.vc_lang_value_var.trace_add("write", lambda *_a: _sync_voice_recommendation(app))

    # ── Confirm step (long texts only; hidden until a plan needs it) ────
    app.vc_confirm_frame = ttk.Labelframe(parent, text=_("Long text: check before starting"))
    app.vc_confirm_frame.columnconfigure(0, weight=1)
    app.vc_confirm_label = ttk.Label(
        app.vc_confirm_frame, textvariable=app.vc_confirm_var, justify="left", wraplength=px(760))
    app.vc_confirm_label.grid(row=0, column=0, sticky="w", padx=8, pady=(6, 4))
    confirm_btns = ttk.Frame(app.vc_confirm_frame)
    confirm_btns.grid(row=1, column=0, sticky="w", padx=8, pady=(0, 8))
    app.vc_confirm_start_btn = ttk.Button(
        confirm_btns, text=_("Start"), style="Accent.TButton", command=lambda: _confirm_start(app))
    app.vc_confirm_measure_btn = ttk.Button(
        confirm_btns, text=_("Measure this computer's speed"), style="Accent.TButton",
        command=lambda: _measure_speed(app))
    app.vc_confirm_restart_btn = ttk.Button(
        confirm_btns, text=_("Start over"), command=lambda: _confirm_restart(app))
    app.vc_confirm_cancel_btn = ttk.Button(
        confirm_btns, text=_("Cancel"), command=lambda: _cancel_generate(app))
    app.vc_confirm_start_btn.pack(side="left")
    app.vc_confirm_measure_btn.pack(side="left")
    app.vc_confirm_cancel_btn.pack(side="left", padx=(8, 0))
    app.vc_confirm_frame.grid(row=3, column=0, sticky="ew", padx=15, pady=(0, 6))
    app.vc_confirm_frame.grid_remove()

    # ── Generate ──────────────────────────────────────────────────────
    out = ttk.Frame(parent)
    out.grid(row=4, column=0, sticky="ew", padx=15, pady=(0, 4))
    out.columnconfigure(5, weight=1)
    app.vc_generate_btn = ttk.Button(
        out, text=_("Generate speech"), style="Accent.TButton", command=lambda: _generate(app))
    app.vc_generate_btn.grid(row=0, column=0, sticky="w")
    app.vc_cancel_btn = ttk.Button(
        out, text=_("Cancel"), command=lambda: _cancel_generate(app), state="disabled")
    app.vc_cancel_btn.grid(row=0, column=1, sticky="w", padx=(8, 0))
    app.vc_play_btn = ttk.Button(
        out, text=_("▶ Play"), command=lambda: _play(app), state="disabled")
    app.vc_play_btn.grid(row=0, column=2, sticky="w", padx=(8, 0))
    app.vc_save_btn = ttk.Button(
        out, text=_("Save As..."), command=lambda: _save(app), state="disabled")
    app.vc_save_btn.grid(row=0, column=3, sticky="w", padx=(8, 0))
    app.vc_progress = ttk.Progressbar(out, mode="determinate", maximum=100, length=px(180))
    app.vc_progress.grid(row=0, column=4, sticky="w", padx=(16, 0))
    for widget in (app.vc_cancel_btn, app.vc_play_btn, app.vc_save_btn, app.vc_progress):
        widget.grid_remove()  # keeps its place for _set_busy / _show_result_buttons
    ttk.Label(parent, textvariable=app.vc_status_var, foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=5, column=0, sticky="w", padx=15, pady=(0, 2))
    app.vc_rules_label = ttk.Label(parent, text=translate(_RULES_TEXT), foreground=tokens.themed(tokens.TEXT_MUTED), wraplength=px(760))
    app.vc_rules_label.grid(row=6, column=0, sticky="w", padx=15, pady=(0, 12))

    _sync_engine(app)
    _on_text_modified(app)


def _speed_text(speed: float) -> str:
    return _("{speed}x", speed=f"{speed:.2f}")


def _is_kokoro(app: Any) -> bool:
    # The stored value, never the label: the label depends on the interface language.
    return app.vc_engine_value_var.get() == "kokoro"


def _choice_changed(app: Any) -> None:
    """The person picked another kind of voice: "Failed." or "Done" of the last job is not
    about it any more."""
    if not (app.vc_busy or app.vc_confirm_open or app.vc_recorder is not None):
        app.vc_status_var.set(_("Idle."))
    _sync_engine(app)


def _sync_engine(app: Any, *, match_voice: bool = True) -> None:
    """Show only the controls the selected model/mode uses."""
    _sync_preview(app)
    engine = app.vc_engine_value_var.get()
    if engine == "omnivoice":
        app.vc_lang_cell.pack(**rtl_layout.pack_kw(
            app.vc_lang_cell, side="left", before=app.vc_speed_title))
    else:
        app.vc_lang_cell.pack_forget()
    low, high = (0.7, 1.4) if engine == "tinyava" else (0.5, 2.0)
    app.vc_speed_scale.configure(from_=low, to=high)
    speed = min(high, max(low, app.vc_speed_var.get()))
    app.vc_speed_var.set(speed)
    app.vc_speed_label.configure(text=_speed_text(speed))
    _sync_voice_recommendation(app)
    app.vc_tinyava_credit.grid_remove()
    if engine != "omnivoice":
        model = _preset_engine(engine)
        if app.vc_voice_engine != engine:
            saved = app.app_config["voice_clone"].get(f"{engine}_voice")
            voice = model.voice_by_key(str(saved or model.DEFAULT_VOICE))
            app.vc_voice_combo.configure(values=[_voice_label(v) for v in model.VOICES])
            app.vc_voice_var.set(_voice_label(voice))
            app.vc_voice_engine = engine
            app.vc_voice_chosen = bool(saved)
        if match_voice:
            _match_voice(app)
        app.vc_omni_frame.grid_remove()
        app.vc_kokoro_frame.grid(row=1, column=0, sticky="ew")
        if engine == "tinyava":
            from core import tts_tinyava

            app.vc_tinyava_credit.grid(row=2, column=1, sticky="w", pady=(0, 6))
            app.vc_engine_state.configure(
                text=_("{model} model: already downloaded", model="tiny-ava")
                if tts_tinyava.files_present() else _tinyava_notice())
        else:
            app.vc_engine_state.configure(
                text=_("Kokoro-82M (Apache-2.0), runs locally -- downloaded.")
                if model.is_downloaded()
                else _("Kokoro-82M (Apache-2.0), runs locally -- not downloaded yet "
                       "(~{size} MB, downloads on first use).",
                       size=model.APPROX_DOWNLOAD_MB))
    else:
        from core import voice_clone as _vc

        app.vc_kokoro_frame.grid_remove()
        app.vc_omni_frame.grid(row=1, column=0, sticky="ew")
        mode = app.vc_mode_var.get()
        for frame, m in ((app.vc_clone_frame, _MODE_CLONE),
                         (app.vc_design_frame, _MODE_DESIGN),
                         (app.vc_auto_label, _MODE_AUTO)):
            if mode == m:
                frame.grid(row=1, column=0, sticky="ew" if m != _MODE_AUTO else "w",
                           padx=(0 if m != _MODE_AUTO else 8), pady=(0, 6))
            else:
                frame.grid_remove()
        app.vc_engine_state.configure(
            text=_("OmniVoice (Apache-2.0, k2-fsa), runs locally -- installed.")
            if _vc.is_available()
            else _("OmniVoice (Apache-2.0, k2-fsa), runs locally -- not downloaded yet "
                   "(~2 GB, downloads on first use)."))
    _sync_lock(app)
    _sync_generate_state(app)
    _save_prefs(app)


def _sync_lock(app: Any) -> None:
    """The voice controls (clips, consent, mode, voice, language, design)
    are locked while a job is planned, confirmed or running: the job is
    spoken with the settings taken at Generate, so the controls must keep
    showing them. Only OmniVoice uses the language picker."""
    locked = bool(app.vc_busy or app.vc_confirm_open)
    plain = "disabled" if locked else "normal"
    picker = "disabled" if locked else "readonly"
    for widget in (app.vc_load_btn, app.vc_remove_btn, app.vc_consent_check,
                   *app.vc_mode_radios):
        widget.configure(state=plain)
    for widget in app.vc_design_widgets:
        widget.configure(state=picker if isinstance(widget, ttk.Combobox) else plain)
    app.vc_voice_combo.configure(state=picker)
    app.vc_lang_combo.configure(state=picker if app.vc_engine_value_var.get() == "omnivoice"
                                else "disabled")
    # A recording in progress keeps its own button off.
    app.vc_record_btn.configure(
        state="disabled" if locked or app.vc_recorder is not None else "normal")


def _consent_required(app: Any) -> bool:
    """True when Generate would clone from reference audio (OmniVoice, clone mode)."""
    return app.vc_engine_value_var.get() == "omnivoice" and app.vc_mode_var.get() == _MODE_CLONE


def _sync_generate_state(app: Any) -> None:
    """Generate is off during a run, and while a clone lacks the permission tick.
    Voice design, the model's own voice and ready-made voices need no tick."""
    blocked = app.vc_busy or (_consent_required(app) and not app.vc_consent_var.get())
    app.vc_generate_btn.configure(state="disabled" if blocked else "normal")
    # Say why the button is grey; never over the status of a job or a recording.
    reason = _("Tick the permission box under the reference clips first.")
    status = app.vc_status_var.get()
    if blocked and not app.vc_busy and status == _("Idle."):
        app.vc_status_var.set(reason)
    elif not blocked and status == reason:
        app.vc_status_var.set(_("Idle."))


def _reset_consent(app: Any) -> bool:
    """Untick the permission box (the reference clips changed, so the tick no
    longer covers them). Returns True when it was ticked."""
    was_ticked = bool(app.vc_consent_var.get())
    app.vc_consent_var.set(False)
    _sync_generate_state(app)
    return was_ticked


def _samples_changed_status(app: Any, untick: bool) -> str:
    count = len(app.vc_samples)
    # Both English forms keep the old "(s)" text; other languages get real plural forms.
    status = ngettext("{n} reference sample(s).", "{n} reference sample(s).", count)
    if untick:
        status += " " + _("The clips changed: tick the permission box again.")
    return display(status)  # joined sentences: shaped once as one line (Linux right to left)


def _voice_chosen(app: Any) -> None:
    app.vc_voice_chosen = True
    _save_prefs(app)


def _match_voice(app: Any) -> None:
    """The Persian and English voices: until the person picks one, the voice that reads the text."""
    if app.vc_engine_value_var.get() != "tinyava" or app.vc_voice_chosen:
        return
    from core import tts_tinyava

    text = app.vc_text.get("1.0", "end-1c")
    english = bool(text.strip()) and not _ARABIC_LETTER.search(text)
    voice = tts_tinyava.voice_by_key("maya" if english else tts_tinyava.DEFAULT_VOICE)
    app.vc_voice_var.set(_voice_label(voice))


def _save_prefs(app: Any) -> None:
    cfg = app.app_config.setdefault("voice_clone", {})
    engine = app.vc_engine_value_var.get()
    new = {"engine": engine, "mode": app.vc_mode_var.get()}
    if engine == "kokoro" or engine == "tinyava" and app.vc_voice_chosen:
        new[f"{engine}_voice"] = _selected_voice(app).key
    if all(cfg.get(k) == v for k, v in new.items()):
        return
    cfg.update(new)
    from core.config import save_config
    try:
        save_config(app.app_config)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save the voice tab preferences")


def _voice_label(voice: Any) -> str:
    from app.domain.languages import subtitle_language_label

    language = voice.language
    if language in ("US English", "UK English"):
        language = language[:3] + subtitle_language_label("English")
    else:
        language = subtitle_language_label(language)
    name = voice.label.partition(" — ")[0]
    gender = getattr(voice, "gender", None)
    if gender:
        if gender == "female":
            return _("{name} — {language}, female", name=name, language=language)
        return _("{name} — {language}, male", name=name, language=language)
    return _("{name} — {language}", name=name, language=language)


def _selected_voice(app: Any) -> Any:
    model = _preset_engine(app.vc_engine_value_var.get())
    label = app.vc_voice_var.get()
    return next((v for v in model.VOICES if _voice_label(v) == label),
                model.voice_by_key(model.DEFAULT_VOICE))


def _text_limit(app: Any) -> "int | None":
    from core import tts_plan

    return tts_plan.text_limit(getattr(app, "app_config", None))


def _on_text_modified(app: Any) -> None:
    try:
        app.vc_text.edit_modified(False)
        n = len(app.vc_text.get("1.0", "end-1c"))
    except Exception:  # noqa: BLE001
        return
    _match_voice(app)
    limit = _text_limit(app)
    # Both English forms are the same text as before; other languages get real plural forms.
    app.vc_count_var.set(
        ngettext("{count} characters", "{count} characters", n, count=f"{n:,}")
        if limit is None
        else ngettext("{count} / {limit} characters", "{count} / {limit} characters", limit,
                      count=f"{n:,}", limit=f"{limit:,}"))
    _schedule_retag(app)


# Re-tagging the whole box takes about 0.3 s for 100k characters of Myanmar text, so while the
# user types it runs once per pause rather than on every keystroke.
_RETAG_DELAY_MS = 150


def _schedule_retag(app: Any) -> None:
    pending = getattr(app, "_vc_retag_after", None)
    if pending is not None:
        try:
            app.vc_text.after_cancel(pending)
        except Exception:  # noqa: BLE001 - already ran
            pass

    def _run() -> None:
        app._vc_retag_after = None
        try:
            _retag_text(app)
        except tk.TclError:
            pass  # the text box was closed in the meantime

    app._vc_retag_after = app.vc_text.after(_RETAG_DELAY_MS, _run)


def _retag_text(app: Any) -> None:
    script_fonts.tag_script_lines(app.vc_text, language=_language_code(app))


def _design_instruct(app: Any) -> str:
    from core.voice_clone import build_instruct

    from core import voice_clone as _vc

    def val(var: Any, values: "tuple[str, ...]") -> "str | None":
        """The model's English value for the label the picker shows."""
        label = var.get()
        if label == _any_label():
            return None
        return next((v for v in values if _design_label(v) == label), label.lower())

    return build_instruct(val(app.vc_gender_var, _vc.DESIGN_GENDERS),
                          val(app.vc_age_var, _vc.DESIGN_AGES),
                          val(app.vc_pitch_var, _vc.DESIGN_PITCHES),
                          val(app.vc_accent_var, _vc.DESIGN_ACCENTS),
                          whisper=bool(app.vc_whisper_var.get()))


def _open_persian_voice_model() -> None:
    # Explicit user action only: no model/runtime install or license acceptance.
    import webbrowser

    webbrowser.open("https://huggingface.co/mehdi-hf/chatterbox-farsi")


def _sync_voice_recommendation(app: Any) -> None:
    if (app.vc_engine_value_var.get() != "tinyava"
            and _language_code(app).split(",", 1)[0].split("-", 1)[0] == "fa"):
        app.vc_recommendation_frame.grid()
    else:
        app.vc_recommendation_frame.grid_remove()


def _language_code(app: Any) -> str:
    """The picked language's codes as the language list holds them
    ("zh-Hans,zh-CN" for Chinese); the font tagging reads them all."""
    name = app.vc_lang_value_var.get()  # the English name; "" = auto-detect
    if not name:
        return ""
    from app.domain.languages import SUBTITLE_LANGUAGES as _LANGS
    return next((c for n, c in _LANGS if n == name), "")


def _omni_language(app: Any) -> str:
    """One plain language code for OmniVoice ("zh" for "zh-Hans,zh-CN"):
    it takes a language, not the list of script and region variants."""
    codes = _language_code(app)
    return codes.split(",")[0].strip().split("-")[0].lower()


# --------------------------------------------------------------- samples


def _refresh_samples_listbox(app: Any) -> None:
    app.vc_samples_listbox.delete(0, "end")
    gaps = getattr(app, "vc_gap_paths", set())
    for path in app.vc_samples:
        mark = "⚠ " if path in gaps else ""
        app.vc_samples_listbox.insert("end", mark + ltr_base(os.path.basename(path)))
    if gaps and not gaps.intersection(app.vc_samples) and getattr(app, "vc_recorder", None) is None:
        _hide_capture_gap(app)


def _hide_capture_gap(app: Any) -> None:
    try:
        app.vc_gap_label.grid_remove()
    except tk.TclError:
        logger.debug("Could not hide the sample warning", exc_info=True)


def _validate_and_add_sample(app: Any, path: str) -> bool:
    """Validate *path* off the Tk thread, then apply the result on it.

    ``validate_reference_sample`` shells out to ffprobe with up to a 60s
    timeout (see ``get_duration``'s own comment) -- a file picked from a
    stalled network mount would otherwise freeze the whole UI for that
    long. The cheap sample-count check still runs synchronously here so
    an over-limit click doesn't even spawn a thread. Return whether queued.
    """
    from core.voice_clone import MAX_REFERENCE_SAMPLES, validate_reference_sample

    if len(app.vc_samples) >= MAX_REFERENCE_SAMPLES:
        show_error(
            app, _("Sample limit reached"),
            _("You can use up to {count} reference clips. "
              "Remove one before adding another.", count=MAX_REFERENCE_SAMPLES),
        )
        return False

    recording = vars(app).get("vc_pending_recordings", {}).get(path)
    ready: list[Callable[[], None]] = []

    def worker() -> None:
        issue = validate_reference_sample(path)
        use_path = path
        if issue is not None and issue.too_long:
            from core.voice_clone import session_work_dir, trim_reference_sample

            name = os.path.splitext(os.path.basename(path))[0]
            try:
                trimmed_path = os.path.join(session_work_dir(), "trimmed_" + name + ".wav")
                trim_reference_sample(path, trimmed_path)
                use_path = trimmed_path
                issue = None  # trimmed clip is within range -- nothing left to warn about
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Voice-clone reference trim failed; using the untrimmed clip"
                )
                # Fall through with the original clip + its "too long"
                # warning, same as before this auto-trim existed.
        from core.synthetic_audio import sha256_file
        from core.voice_clone import ReferenceIssue

        digest = ""
        if issue is None or not issue.blocking:
            try:
                digest = sha256_file(use_path)
            except OSError:
                issue = ReferenceIssue(use_path, _("The selected file changed. Choose it again."), blocking=True)

        def apply() -> None:
            pending = vars(app).get("vc_pending_recordings", {})
            if use_path != path and path in pending:
                pending[use_path] = pending.pop(path)
            _finish_adding_sample(app, use_path, issue, digest)
        if recording is None:
            app.post_to_main(apply)
        else:
            ready.append(apply)

    from core._threads import safe_thread
    try:
        thread = safe_thread(worker, name="voice-clone-validate-sample")
    except RuntimeError as error:
        show_error(app, _("Could not use this clip"), str(error))
        return False
    if recording is not None:
        # A full main queue can drop callbacks. Poll this take independently.
        def poll() -> None:
            if vars(app).get("vc_pending_recordings", {}).get(path) is not recording:
                return
            if thread is not None and thread.is_alive():
                app.after(50, poll)
            elif ready:
                ready.pop()()
            else:
                _settle_reference(app, path, False)
        app.after(50, poll)
    return True


def _settle_reference(app: Any, path: str, accepted: bool) -> None:
    from core._threads import safe_thread

    recorder = vars(app).get("vc_pending_recordings", {}).pop(path, None)
    if recorder is None:
        return
    if accepted:
        try:
            safe_thread(recorder.finish_reference, name="voice-reference-marker")
            return
        except RuntimeError:
            pass
    recorder.release_interrupted_reference()


def _finish_adding_sample(app: Any, path: str, issue: "Any", digest: str = "") -> None:
    from core.voice_clone import MAX_REFERENCE_SAMPLES

    # A recording or a slow validation can finish after Generate locked
    # the list. Keep the clip for the next draft without changing consent.
    if app.vc_busy or app.vc_confirm_open:
        vars(app).setdefault("vc_deferred_samples", []).append((path, issue, digest))
        return

    # Re-check the limit here (not just in _validate_and_add_sample): two
    # validations can be in flight at once (e.g. a Record in progress and
    # a Load dialog started while it runs), and this is the only point
    # where the actual append happens -- always on the Tk thread, so this
    # check-then-append is race-free even if both validations land here.
    if len(app.vc_samples) >= MAX_REFERENCE_SAMPLES:
        _settle_reference(app, path, False)
        show_error(
            app, _("Sample limit reached"),
            _("You can use up to {count} reference clips. "
              "Remove one before adding another.", count=MAX_REFERENCE_SAMPLES),
        )
        return
    if issue is not None:
        title = _("Could not use this clip") if issue.blocking else _("This clip may not work well")
        show_error(app, title, issue.message)
        if issue.blocking:
            _settle_reference(app, path, False)
            return
        # Still added -- the user may know better than the heuristic
        # (e.g. a clip a hair under/over the recommended range).
    vars(app).setdefault("vc_sample_digests", [""] * len(app.vc_samples)).append(digest)
    app.vc_samples.append(path)
    _refresh_samples_listbox(app)
    app.vc_status_var.set(_samples_changed_status(app, _reset_consent(app)))
    _settle_reference(app, path, True)


def _record_sample(app: Any) -> None:
    if getattr(app, "vc_recorder", None) is not None:
        return
    from core.recorder import Recorder, mic_availability_reason, mic_available
    from core.voice_clone import MAX_REFERENCE_SAMPLES, session_work_dir

    if getattr(app, "_live_scanning", False):
        # The Live tab's scan is still importing the sound library: asking here would wait for it.
        from app.widgets.live_tab import SOUND_NOT_READY
        show_error(app, _("Cannot record"), translate(SOUND_NOT_READY))
        return
    if not mic_available():
        from core.recorder import portaudio_install_command
        command = portaudio_install_command()
        show_error(
            app, _("Cannot record"),
            _("This computer cannot capture microphone audio yet.") + (f"\n\n{command}" if command else ""),
            detail="\n".join(filter(None, (mic_availability_reason(), command))),
        )
        return
    if len(app.vc_samples) >= MAX_REFERENCE_SAMPLES:
        show_error(
            app, _("Sample limit reached"),
            _("You can use up to {count} reference clips.", count=MAX_REFERENCE_SAMPLES),
        )
        return

    from app import mac_permissions
    if mac_permissions.is_macos():
        from app.widgets.live_tab import _mac_mic_gate
        if not _mac_mic_gate(app, "mic"):
            return
        # The notice runs a nested event loop.
        if (app.vc_recorder is not None or app.vc_busy or app.vc_confirm_open
                or len(app.vc_samples) >= MAX_REFERENCE_SAMPLES):
            return

    try:
        out_path = os.path.join(
            session_work_dir(), f"sample_{len(app.vc_samples) + 1}.wav"
        )
        recorder = Recorder(output_path=out_path, mode="mic", max_mic_seconds=_SAMPLE_SECONDS)
        recorder.recover_reference = True
        recorder.start()
    except Exception as e:  # noqa: BLE001
        if command := getattr(e, "install_command", ""):
            show_error(app, _("Cannot record"),
                       _("To use the microphone, install this package and try again:") + f"\n\n{command}",
                       detail=f"{e}\n{command}")
            return
        show_error(app, _("Could not start recording"), str(e))
        return
    app.vc_recorder = recorder
    app.vc_recording_end = time.monotonic() + _SAMPLE_SECONDS
    if getattr(app, "vc_gap_label", None) is not None:
        _hide_capture_gap(app)
    app.vc_recording_stopping = False
    app.vc_record_btn.configure(state="disabled")
    _tick_recording(app, _SAMPLE_SECONDS)


def _show_capture_gap(app: Any, recorder: Any) -> None:
    label = getattr(app, "vc_gap_label", None)
    if label is not None and getattr(recorder, "gap_detected", False):
        path = getattr(recorder, "output_path", "")
        if path:
            vars(app).setdefault("vc_gap_paths", set()).add(path)
        try:
            label.grid(row=3, column=0, sticky="w", padx=8, pady=(0, 6))
        except tk.TclError:
            logger.debug("Could not display the sample warning", exc_info=True)


def _tick_recording(app: Any, seconds_left: int) -> None:
    from math import ceil

    recorder = app.vc_recorder
    if recorder is None or getattr(app, "vc_recording_stopping", False):
        return
    seconds_left = max(0, min(seconds_left, ceil(app.vc_recording_end - time.monotonic())))
    remaining = getattr(recorder, "sample_seconds_left", None)
    if isinstance(remaining, (int, float)) and remaining < seconds_left:
        seconds_left = max(0, ceil(remaining))
    if not (app.vc_busy or app.vc_confirm_open):
        app.vc_status_var.set(_("Recording... {seconds}s", seconds=seconds_left))
    _show_capture_gap(app, recorder)
    if seconds_left <= 0:
        app.vc_recording_after_id = None
        if getattr(recorder, "recover_reference", False):
            _stop_reference(app, recorder)
        else:
            _finish_recording(app)
        return
    app.vc_recording_after_id = app.after(
        1000, lambda: _tick_recording(app, seconds_left - 1)
        if app.vc_recorder is recorder and not getattr(app, "vc_recording_stopping", False) else None
    )


def _poll_recording_stop(app: Any, recorder: Any) -> None:
    """Keep ownership until capture exits; never repeat native stop work."""
    def check() -> None:
        if (app.vc_recorder is not recorder
                or app.vc_recording_after_id != after_id):
            return
        app.vc_recording_after_id = None
        if recorder.is_running():
            _poll_recording_stop(app, recorder)
            return
        recorder.release_interrupted_reference()
        app.vc_recorder = None
        app.vc_recording_stopping = False
        _sync_lock(app)
        if (not (app.vc_busy or app.vc_confirm_open)
                and app.vc_status_var.get() == _("Stopping...")):
            app.vc_status_var.set(_("Idle."))

    after_id = app.after(100, check)
    app.vc_recording_after_id = after_id


def _stop_reference(app: Any, recorder: Any) -> None:
    """Wait for the device and final disk sync off Tk. Keep the recovery
    marker until the window accepts the result, even if Quit wins the race.
    """
    from concurrent.futures import Future
    from core._threads import safe_thread

    result: Future[str] = Future()
    finish = getattr(recorder, "finish_reference", None)
    app.vc_recording_stop = result
    app.vc_recording_stopping = True

    def worker() -> None:
        try:
            path = recorder.stop(defer_reference=True) if finish else recorder.stop()
        except Exception as error:
            result.set_exception(error)
        else:
            result.set_result(path)

    def check() -> None:
        if app.vc_recorder is not recorder or app.vc_recording_stop is not result:
            return
        if not result.done():
            app.vc_recording_after_id = app.after(50, check)
            return
        app.vc_recording_after_id = app.vc_recording_stop = None
        queued = _finish_recording(app, result)
        if finish is None or recorder.is_running():
            return  # The timeout poll still owns the file.
        if result.exception() is not None or recorder.last_error:
            recorder.release_interrupted_reference()
            return
        if queued:
            return  # Acceptance may also be deferred behind a generation.
        path = result.result()
        vars(app).setdefault("vc_pending_recordings", {})[path] = recorder
        _settle_reference(app, path, queued is None)

    try:
        safe_thread(worker, name="voice-reference-stop")
    except RuntimeError as error:
        recorder.request_stop()
        result.set_exception(error)
    if not result.done() and not (app.vc_busy or app.vc_confirm_open):
        app.vc_status_var.set(_("Stopping..."))
    check()


def _finish_recording(app: Any, result: Any = None) -> bool | None:
    recorder = app.vc_recorder
    if recorder is None or (result is None and getattr(app, "vc_recording_stopping", False)):
        return
    app.vc_recording_stopping = True

    def report_failure(error: Any, path: str) -> None:
        # Keep recovery instructions visible even while Details is collapsed.
        kept = (_("The recording file was kept at:\n{path}\nIt may be incomplete.", path=path)
                if os.path.isfile(path) else "")
        show_error(app, _("Recording failed"), kept or _("Recording failed"), detail=str(error))

    try:
        path = result.result() if result is not None else recorder.stop()
    except Exception as e:  # noqa: BLE001
        pending = recorder.is_running()
        if pending:
            _poll_recording_stop(app, recorder)
        else:
            app.vc_recorder = None
            app.vc_recording_stopping = False
        _sync_lock(app)
        report_failure(e, recorder.output_path)
        if not (getattr(app, "vc_busy", False) or getattr(app, "vc_confirm_open", False)):
            app.vc_status_var.set(_("Stopping...") if app.vc_recorder is not None else _("Idle."))
        return
    pending = recorder.is_running()
    if pending:
        _poll_recording_stop(app, recorder)
    else:
        app.vc_recorder = None
        app.vc_recording_stopping = False
    _sync_lock(app)  # stays off when a job started while this was recording
    _show_capture_gap(app, recorder)
    recording_error = getattr(recorder, "last_error", None)
    if recording_error:
        report_failure(recording_error, path)
        if not (getattr(app, "vc_busy", False) or getattr(app, "vc_confirm_open", False)):
            app.vc_status_var.set(_("Stopping...") if app.vc_recorder is not None else _("Idle."))
        return
    if pending:
        return
    if getattr(recorder, "reference_silent", False):
        from app import mac_permissions
        if not (app.vc_busy or app.vc_confirm_open):
            app.vc_status_var.set(_("Idle."))
        if mac_permissions.is_macos():
            from app.dialogs.mac_permission import show_mic_notice
            show_mic_notice(app, mac_permissions.REASON_BLOCKED)
        else:
            from app.widgets.live_tab import _SILENT_HINT
            show_error(app, _("Recording failed"), translate(_SILENT_HINT))
        return
    if not (getattr(app, "vc_busy", False) or getattr(app, "vc_confirm_open", False)):
        app.vc_status_var.set(_("Idle."))
    if result is not None and getattr(recorder, "finish_reference", None):
        vars(app).setdefault("vc_pending_recordings", {})[path] = recorder
    return _validate_and_add_sample(app, path)


def _load_sample(app: Any) -> None:
    path = filedialog.askopenfilename(
        parent=app, title=_("Load reference voice clip"),
        filetypes=[(_("Audio"), "*.wav *.mp3 *.m4a *.flac *.ogg"), (_("All files"), "*.*")],
    )
    if not path:
        return
    _validate_and_add_sample(app, path)


def _remove_sample(app: Any) -> None:
    sel = app.vc_samples_listbox.curselection()
    if not sel:
        return
    idx = sel[0]
    removed = app.vc_samples.pop(idx)
    if idx < len(vars(app).get("vc_sample_digests", [])):
        del app.vc_sample_digests[idx]
    _refresh_samples_listbox(app)
    if removed not in app.vc_samples:
        getattr(app, "vc_gap_paths", set()).discard(removed)
    app.vc_status_var.set(_samples_changed_status(app, _reset_consent(app)))


# --------------------------------------------------------------- generate


def _set_busy(app: Any, busy: bool) -> None:
    app.vc_busy = busy
    if busy:
        app.vc_play_request = None
    _sync_generate_state(app)
    app.vc_preview_btn.configure(state="disabled" if busy else "normal")
    app.vc_cancel_btn.configure(state="normal" if busy else "disabled")
    for widget in (app.vc_cancel_btn, app.vc_progress):  # nothing to cancel or to wait for: hidden
        if busy:
            widget.grid()
        else:
            widget.grid_remove()
    app.vc_engine_combo.configure(state="disabled" if busy else "readonly")
    _sync_lock(app)
    if busy:
        app.vc_progress.configure(value=0)


def _show_result_buttons(app: Any) -> None:
    """Play and Save As appear with the first result and stay for the rest of the session."""
    for button in (app.vc_play_btn, app.vc_save_btn):
        button.configure(state="normal")
        button.grid()


def _set_progress(app: Any, fraction: float) -> None:
    app.post_to_main(lambda: app.vc_progress.configure(value=max(0.0, min(1.0, fraction)) * 100))


def _sync_preview(app: Any) -> tuple[str, bool]:
    """Refresh the button and tell a click whether it still means the same thing."""
    engine = app.vc_engine_value_var.get()
    box = app.vc_text
    bounds = tuple(map(str, box.tag_ranges("sel"))) if engine != "omnivoice" else ()
    text = ""
    if len(bounds) == 2:
        first, last = bounds
        start = box.search(r"\S", first, stopindex=last, regexp=True)
        if start:
            # One character of lookahead for a word or cluster crossing the limit.
            end = f"{start}+81c"
            text = box.get(start, last if box.compare(last, "<", end) else end).strip()
    label = _("▶ Preview selection") if text else _("▶ Preview")
    state = (engine, bounds if text else (), text)
    current = (getattr(app, "vc_preview_state", None) == state
               and app.vc_preview_btn.cget("text") == label)
    app.vc_preview_state = state
    app.vc_preview_btn.configure(text=label)
    return text, current and len(bounds) <= 2


def _preview(app: Any) -> None:
    """Speak the selected passage or the ready-made voice's usual sample."""
    from core import tts_job

    if app.vc_busy or app.vc_confirm_open:
        return
    text, current = _sync_preview(app)
    engine = app.vc_engine_value_var.get()
    if not current or engine == "omnivoice":
        return
    voice = _selected_voice(app)
    if text:
        text = tts_job.split_text(text, 80)[0].strip()
        if _kokoro_refused(app, text):
            return
        # A short number can expand past TinyAva's single-pass budget.
        text = tts_job.split_for_engine(engine, text, voice.key)[0].strip()
        if not tts_job.has_speech(text):
            show_error(app, _("No text"), _("Type the text you want spoken."))
            return
        app.vc_plan = None
        _generate_preset(app, text, play_when_done=True, selection=True)
        return
    app.vc_plan = None  # a preview is not a job: no plan, no speed measurement
    _generate_preset(app, _PREVIEW_TEXT.get(voice.language, _PREVIEW_TEXT["US English"]),
                     play_when_done=True)


def _omni_refused(app: Any) -> bool:
    """True (and the reason shown) when an OmniVoice clone cannot start yet."""
    if app.vc_mode_var.get() != _MODE_CLONE:
        return False
    if not app.vc_samples:
        show_error(app, _("No reference voice"),
                   _('Record or load at least one reference clip first, or '
                     'choose "{design}" / "{auto}".',
                     design=_("Design a voice"), auto=_("Let the model choose")))
        return True
    if not app.vc_consent_var.get():
        # Generate is disabled until the tick; this guards other callers.
        app.vc_status_var.set(_("Tick the permission box under the reference clips first."))
        return True
    return False


# Letters Persian has and Arabic lacks; and letters of the other languages in this script
# (Urdu, Kurdish, Arabic), which the Persian voices do not read.
_ARABIC_LETTER = re.compile("[\u0620-\u064a\u066e-\u06d3\u06fa-\u06ff]")
_PERSIAN_LETTERS = frozenset("پچژگکی")
_NOT_PERSIAN_LETTERS = frozenset("ٹڈڑںےہھةێۆڵڕ")


def _looks_persian(text: str) -> bool:
    letters = set(text)
    return bool(letters & _PERSIAN_LETTERS) and not letters & _NOT_PERSIAN_LETTERS


def _kokoro_refused(app: Any, text: str) -> bool:
    """True (and the reason shown) when the text is mostly in a script the
    picked ready-made voices (Kokoro or tiny-ava) cannot read: they would make
    no usable speech, after a download the first time."""
    from core import tts_kokoro, tts_tinyava

    if app.vc_engine_value_var.get() == "tinyava":
        script = tts_kokoro.unsupported_script(text, tts_tinyava.READABLE_SCRIPTS)
    else:
        script = tts_kokoro.unsupported_script(text)
    if script is None:
        return False
    # Persian has its own small, fast voices; every other script needs OmniVoice.
    persian = script == "Arabic" and _looks_persian(text)
    show_error(
        app, _("Voice"),
        _("These voices cannot read this text. Choose “{choice}” for this language.",
          choice=translate(_ENGINE_TINYAVA if persian else _ENGINE_OMNI)),
    )
    return True


def _offer_kept_clips(app: Any, text: str, speed: float) -> bool:
    """A clone with no clips in the list: when an earlier job for this exact
    text kept its reference clips (``core.tts_job.Job.keep_references``),
    put them back in the list for the user to tick, and return True (this
    press only offers them). The list is not saved between sessions and a
    recorded clip's scratch folder is swept, so this is how an unfinished
    clone job continues after a restart."""
    from core import tts_job

    if app.vc_mode_var.get() != _MODE_CLONE or app.vc_samples:
        return False
    digests: list[str] = []
    found = tts_job.find_kept_references(
        "omnivoice", text, {"mode": _MODE_CLONE, "language": _omni_language(app)}, speed, digests=digests)
    if found is None:
        return False
    clips, finished = found
    app.vc_samples[:] = clips
    app.vc_sample_digests = digests
    _refresh_samples_listbox(app)
    _reset_consent(app)
    app.vc_status_var.set(
        _("The reference clips kept with the finished job for this text are back in the "
          "list: tick the permission box, then press Generate again.") if finished
        else _("The reference clips kept with the unfinished job for this text are back in the "
               "list: tick the permission box, then press Generate again."))
    return True


def _generate(app: Any) -> None:
    """Generate pressed: check the text, then plan the job off the Tk thread
    (the OmniVoice device check imports torch). A short job starts at once;
    a long one gets the confirm step first."""
    from core import tts_plan

    text = app.vc_text.get("1.0", "end").strip()
    if not text:
        show_error(app, _("No text"), _("Type the text you want spoken."))
        return
    limit = _text_limit(app)
    if limit is not None and len(text) > limit:
        show_error(
            app, _("Text too long"),
            _("Text is {count} characters; the limit for one job is "
              "{limit} (about 90 minutes of speech). Split the text, or turn "
              'on "No text length limit" under Advanced settings > App behaviour.',
              count=f"{len(text):,}", limit=f"{limit:,}"),
        )
        return
    engine = app.vc_engine_value_var.get()
    if engine != "omnivoice" and _kokoro_refused(app, text):
        return
    speed = float(app.vc_speed_var.get() or 1.0)
    if engine == "omnivoice" and _offer_kept_clips(app, text, speed):
        return
    if engine == "omnivoice" and _omni_refused(app):
        return
    if (engine == "omnivoice" and app.vc_mode_var.get() != _MODE_CLONE
            and len(text) > tts_plan.MAX_PASS_CHARS):
        show_error(
            app, _("Text too long for this voice"),
            _("Text is {count} characters. A designed voice and the "
              "model's own voice speak at most {limit} "
              "characters in one go: each piece of a longer text would get a "
              "different voice. Clone a voice from a recording, or use Kokoro, "
              "for longer texts.",
              count=f"{len(text):,}", limit=f"{tts_plan.MAX_PASS_CHARS:,}"),
        )
        return
    settings = _voice_settings(app, engine)
    voice = _job_voice(engine, settings)
    approved = tuple(vars(app).get("vc_sample_digests", ())) if settings.get("samples") else ()
    _set_busy(app, True)
    cancel_event = threading.Event()
    app.vc_cancel_event = cancel_event
    app.vc_planning = True
    _lock_draft(app, True)
    app.vc_status_var.set(_("Estimating the time..."))

    def worker() -> None:
        try:
            plan = _make_plan(engine, text, speed, voice)
            if approved and approved != plan.reference_hashes:
                def changed() -> None:
                    app.vc_planning = False
                    _lock_draft(app, False)
                    _reset_consent(app)
                    _generate_failed(app, _("The selected file changed. Choose it again."))
                _post_result(app, changed)
                return
            plan.settings = settings
        except Exception as e:  # noqa: BLE001
            logger.exception("Could not plan the text-to-voice job")
            message = shown_error(e)

            def failed() -> None:
                app.vc_planning = False
                _lock_draft(app, False)
                _generate_failed(app, message)
            _post_result(app, failed)
            return
        _post_result(app, lambda: _on_plan(app, plan, cancel_event))

    _launch_generation(app, worker, "voice-plan")


def _launch_generation(app: Any, worker: Callable[[], None], name: str) -> None:
    """A refused thread cannot post the completion that unlocks the tab."""
    from core._threads import safe_thread

    try:
        safe_thread(worker, name=name)
    except RuntimeError as error:
        if getattr(app, "vc_planning", False):
            app.vc_planning = False
            _lock_draft(app, False)
        _generate_failed(app, shown_error(error))


def _voice_settings(app: Any, engine: str) -> "dict[str, Any]":
    """The voice controls at Generate (see ``_JobPlan.settings``)."""
    if engine != "omnivoice":
        return {"voice_key": _selected_voice(app).key}
    mode = app.vc_mode_var.get()
    return {"mode": mode,
            "samples": list(app.vc_samples) if mode == _MODE_CLONE else [],
            "instruct": _design_instruct(app) if mode == _MODE_DESIGN else "",
            "language": _omni_language(app),
            "consent": mode == _MODE_CLONE and bool(app.vc_consent_var.get())}


def _job_voice(engine: str, settings: "dict[str, Any]") -> "dict[str, Any] | None":
    """What makes the voice of a piece-by-piece job, or None when the job
    runs in one pass (OmniVoice's designed and own voices change with every
    pass, so they are never split)."""
    if engine != "omnivoice":
        return {"voice": settings["voice_key"]}
    if settings["mode"] != _MODE_CLONE:
        return None
    return {"mode": _MODE_CLONE, "language": settings["language"],
            "references": list(settings["samples"])}


def _make_plan(engine: str, text: str, speed: float,
               voice: "dict[str, Any] | None" = None) -> _JobPlan:
    """Device, stored speed figure, estimate and disk check for one job, and
    the piece-by-piece job when the text is longer than one piece. Runs off
    the Tk thread; never downloads or loads a model."""
    from core import tts_job, voice_clone
    from core.synthetic_audio import sha256_file

    if engine != "omnivoice":
        installed = _preset_engine(engine).is_downloaded()
        device = "cpu"
    else:
        installed = voice_clone.is_available()
        device = voice_clone.default_device() if installed else "cpu"
    plan = _JobPlan(engine=engine, text=text, speed=speed, device=device,
                    version="", hardware="", installed=installed,
                    calibration=None, estimate=None, disk=None, voice=voice)
    if voice is not None:
        identity = dict(voice)
        if "references" in identity:
            # The clips' contents, not their paths, identify the voice.
            plan.reference_hashes = tuple(sha256_file(p) for p in identity["references"])
            identity["references"] = list(plan.reference_hashes)
        if len(tts_job.split_for_engine(engine, text, str(voice.get("voice") or ""))) > 1:
            plan.job = tts_job.open_job(engine, text, identity, speed)
            plan.resume_done = len(plan.job.done)
    _replan(plan)
    return plan


def _replan(plan: _JobPlan) -> None:
    """(Re)compute everything in *plan* that depends on the device and the
    stored speed figure."""
    from core import tts_plan

    plan.version = tts_plan.engine_version(plan.engine)
    plan.hardware = tts_plan.hardware_fingerprint(plan.device)
    plan.calibration = tts_plan.load_calibration(
        plan.engine, plan.device, plan.version, plan.hardware)
    plan.estimate = tts_plan.estimate(
        plan.text, plan.engine, plan.device, plan.calibration, plan.speed)
    _check_disk(plan)


def _check_disk(plan: _JobPlan) -> None:
    """Free space for the job; a piece-by-piece job needs room for the
    pieces still to write plus the joined file."""
    from core import tts_plan

    need = None
    job = plan.job
    if _finished(plan):
        need = 0  # the file is already there: nothing new to write
    elif job is not None:
        need = tts_plan.piece_job_need_bytes(plan.estimate, _left_share(plan))
    plan.disk = tts_plan.check_disk(plan.estimate, need_bytes=need)


def _finished(plan: _JobPlan) -> bool:
    """True when an earlier run already joined this job's file."""
    return plan.job is not None and bool(plan.job.finished)


def _left_share(plan: _JobPlan) -> float:
    """Share of the job's speech still to speak (1.0 for a new job)."""
    job = plan.job
    if job is None or not job.total_units:
        return 1.0
    return max(0.0, 1.0 - job.done_units / job.total_units)


def _too_big(plan: _JobPlan) -> bool:
    """True when the speech could outgrow one WAV file (4 GB)."""
    from core import tts_plan

    return plan.estimate.size_high > tts_plan.MAX_WAV_BYTES


def _can_start(plan: _JobPlan) -> bool:
    return (not getattr(plan.job, "read_error", None)
            and plan.disk.ok and not _too_big(plan))


def _on_plan(app: Any, plan: _JobPlan, cancel_event: threading.Event) -> None:
    from core import tts_plan

    if getattr(app, "vc_planning", False):
        _lock_draft(app, False)
    app.vc_planning = False
    if cancel_event.is_set():
        _generate_cancelled(app)
        return
    app.vc_plan = plan
    # A job that cannot start (no disk space, too big) always gets the
    # confirm step, which says why: it never starts on its own.
    if (tts_plan.needs_confirm(plan.estimate) or plan.resume_done or _finished(plan)
            or getattr(plan.job, "output_changed", False)
            or not _can_start(plan)):
        _show_confirm(app)
    else:
        _start(app)


def _can_measure(plan: _JobPlan) -> bool:
    """Only Kokoro has a measuring run (a few seconds); OmniVoice's first real
    job is its measurement (one pass takes over a minute on a CPU)."""
    return (plan.engine == "kokoro" and plan.installed and not plan.resume_done
            and not _finished(plan)
            and not getattr(plan.job, "read_error", None)
            and not getattr(plan.job, "output_changed", False)
            and plan.calibration is None and not plan.measure_failed)


def _time_hint(plan: _JobPlan) -> str:
    """'about 12–18 minutes on this computer' or similar ('' = no figure)."""
    from core import tts_plan

    est = plan.estimate
    if est is None or est.time_high is None:
        return ""
    span = tts_plan.format_duration_range(est.time_low, est.time_high)
    if est.measured:
        return _("{time} on this computer", time=span)
    return _("{time} (estimated, not measured on this computer yet)", time=span)


def _time_line(plan: _JobPlan, resumed: bool) -> str:
    """The confirm step's time line: the whole job, or the pieces a continued job has left.

    Every case is one whole sentence for translators; the "pieces left" forms are plurals
    (both English forms are the same text as before)."""
    from core import tts_plan

    est = plan.estimate
    seconds = f"{tts_plan.min_calibration_audio(plan.engine):.0f}"
    left = len(plan.job.pending()) if resumed and plan.job is not None else 0
    if est.time_high is None:
        if resumed:
            return ngettext(
                "Time left for the {n} unfinished pieces: not known yet for this device; "
                "the first run with at least {seconds} seconds of speech measures this "
                "computer.",
                "Time left for the {n} unfinished pieces: not known yet for this device; "
                "the first run with at least {seconds} seconds of speech measures this "
                "computer.", left, seconds=seconds)
        return _("Time: not known yet for this device; the first run with at least "
                 "{seconds} seconds of speech measures this computer.", seconds=seconds)
    share = _left_share(plan) if resumed else 1.0
    span = tts_plan.format_duration_range(est.time_low * share, est.time_high * share)
    if est.measured:
        if resumed:
            return ngettext(
                "Time left for the {n} unfinished pieces on this computer: {time} "
                "(measured on this computer).",
                "Time left for the {n} unfinished pieces on this computer: {time} "
                "(measured on this computer).", left, time=span)
        return _("Time on this computer: {time} (measured on this computer).", time=span)
    if _can_measure(plan) and not resumed:  # a continued job is never offered the measuring run
        return _("Time: {time} on a typical computer. Measure this computer's speed first "
                 "(about 10 seconds, done once) for its own range.", time=span)
    if resumed:
        return ngettext(
            "Time left for the {n} unfinished pieces: {time}, estimated from a reference "
            "computer; the first run with at least {seconds} seconds of speech measures this "
            "computer.",
            "Time left for the {n} unfinished pieces: {time}, estimated from a reference "
            "computer; the first run with at least {seconds} seconds of speech measures this "
            "computer.", left, time=span, seconds=seconds)
    return _("Time: {time}, estimated from a reference computer; the first run with at "
             "least {seconds} seconds of speech measures this computer.",
             time=span, seconds=seconds)


def _confirm_text(plan: _JobPlan) -> str:
    from core import tts_plan

    est, disk = plan.estimate, plan.disk
    lines = []
    job = plan.job
    if getattr(job, "read_error", None):
        return _("Not started: {error}", error=job.read_error)
    if getattr(job, "output_changed", False):
        lines.append(_("The selected file changed. Choose it again."))
    if job is not None and _finished(plan):
        speech = tts_plan.format_duration_range(job.finished_audio_seconds,
                                                job.finished_audio_seconds)
        return _("This text was already spoken with this voice and speed ({speech} of "
                 "speech, finished earlier). Use that file, or start over to speak it "
                 "again.", speech=speech)
    resumed = bool(job is not None and plan.resume_done)
    if job is not None and resumed:
        total = len(job.spoken())
        lines.append(ngettext(
            "Unfinished job found for this text and voice: {done} of {n} pieces are done. "
            "Continue it, or start over.",
            "Unfinished job found for this text and voice: {done} of {n} pieces are done. "
            "Continue it, or start over.", total, done=plan.resume_done))
    # A continued job speaks only the pieces left: its time is their share.
    lines.append(_time_line(plan, resumed))
    lines.append(_("Speech: {speech}. File: {size} (WAV).",
                   speech=tts_plan.format_duration_range(est.audio_low, est.audio_high),
                   size=tts_plan.format_size_range(est.size_low, est.size_high)))
    if not plan.installed:
        lines.append(_tinyava_notice() if plan.engine == "tinyava" else
                     translate(_KOKORO_DOWNLOAD_LINE if plan.engine == "kokoro"
                               else _OMNI_DOWNLOAD_LINE))
    drive = Path(disk.folder).anchor or disk.folder
    if _too_big(plan):
        lines.append(_(
            "This text is too long for one audio file: a WAV file holds at most "
            "4 GB (about 24 hours of speech). Split the text into parts."))
    elif disk.ok:
        lines.append(_("Free disk space: {free} on {drive}",
                       free=tts_plan.format_size(disk.free_bytes), drive=drive))
    else:
        lines.append(_(
            "Not enough free disk space: this needs about {need} plus {margin} kept free "
            "on {drive} and only {free} is free. Free some space, then try again.",
            need=tts_plan.format_size(disk.need_bytes),
            margin=tts_plan.format_size(disk.margin_bytes), drive=drive,
            free=tts_plan.format_size(disk.free_bytes)))
    return "\n".join(lines)


def _lock_draft(app: Any, locked: bool) -> None:
    """Keep the visible text and speed aligned with the estimate."""
    app.vc_text.configure(state="disabled" if locked else "normal")
    app.vc_speed_scale.state(["disabled" if locked else "!disabled"])


def _show_confirm(app: Any) -> None:
    """Show (or refresh) the confirm step for ``app.vc_plan``."""
    plan = app.vc_plan
    app.vc_confirm_var.set(_confirm_text(plan))
    measure = _can_measure(plan)
    for btn in (app.vc_confirm_start_btn, app.vc_confirm_measure_btn,
                app.vc_confirm_restart_btn):
        btn.pack_forget()
    finished = _finished(plan)
    app.vc_confirm_start_btn.configure(
        text=_("Use the finished file") if finished
        else _("Continue the unfinished job") if plan.resume_done else _("Start"))
    shown = app.vc_confirm_measure_btn if measure else app.vc_confirm_start_btn
    changed = getattr(plan.job, "output_changed", False)
    if not changed:
        shown.pack(**rtl_layout.pack_kw(shown, side="left", before=app.vc_confirm_cancel_btn))
    shown.configure(state="normal" if not changed and (finished or _can_start(plan)) else "disabled")
    if plan.resume_done or finished or changed:
        app.vc_confirm_restart_btn.pack(**rtl_layout.pack_kw(
            app.vc_confirm_restart_btn, side="left", padx=(8, 0), before=app.vc_confirm_cancel_btn))
        app.vc_confirm_restart_btn.configure(
            state="normal" if _can_start(plan) else "disabled")
    app.vc_confirm_cancel_btn.configure(state="normal")
    app.vc_confirm_frame.grid()
    app.vc_generate_btn.configure(style="TButton")  # one blue button: the panel's own
    # The plan is for this exact text and speed.
    _lock_draft(app, True)
    app.vc_confirm_open = True
    _sync_lock(app)
    if changed:
        app.vc_status_var.set(_("The selected file changed. Choose it again."))
    elif getattr(plan.job, "read_error", None):
        app.vc_status_var.set(_("Failed."))
    elif _finished(plan):
        app.vc_status_var.set(_("This text was already spoken with this voice."))
    elif _too_big(plan):
        app.vc_status_var.set(_("This text is too long for one audio file."))
    elif not plan.disk.ok:
        app.vc_status_var.set(_("Not enough free disk space for this text."))
    elif measure:
        app.vc_status_var.set(_("Long text: measure this computer's speed, or Cancel."))
    else:
        app.vc_status_var.set(_("Long text: check the estimate, then Start or Cancel."))


def _close_confirm(app: Any) -> None:
    app.vc_confirm_frame.grid_remove()
    app.vc_generate_btn.configure(style="Accent.TButton")
    _lock_draft(app, False)
    app.vc_confirm_open = False
    app.vc_measuring = False
    _sync_lock(app)


def _confirm_start(app: Any) -> None:
    plan = app.vc_plan
    if app.vc_confirm_open and plan is not None and _finished(plan):
        _close_confirm(app)
        _check_finished(app, plan)
        return
    if (not app.vc_confirm_open or plan is None or not _can_start(plan)
            or getattr(plan.job, "output_changed", False)):
        return
    # The panel may have been open for a while: check the space again.
    _check_disk(plan)
    if not plan.disk.ok:
        _show_confirm(app)
        return
    _close_confirm(app)
    _start(app)


def _check_finished(app: Any, plan: _JobPlan) -> None:
    """Recheck the offered take off the UI thread, including its audio digest."""
    from core import tts_job

    cancel = threading.Event()
    app.vc_cancel_event = cancel
    app.vc_planning = True
    app.vc_status_var.set(_("Preparing..."))

    def worker() -> None:
        error = ""
        busy = False
        try:
            plan.job.reuse_finished()
        except tts_job.JobChanged:
            error = _("The selected file changed. Choose it again.")
        except Exception as exc:
            # Even an exception with no message must unlock the tab and
            # prevent a success notification for a take we could not check.
            error = str(exc) or type(exc).__name__
            busy = isinstance(exc, tts_job.JobBusy)

        def finish() -> None:
            app.vc_planning = False
            if cancel.is_set():
                _generate_cancelled(app)
            elif error:
                _generate_failed(app, error, busy=busy)
            else:
                _use_finished(app, plan)

        _post_result(app, finish)

    _launch_generation(app, worker, "voice-check-finished")


def _use_finished(app: Any, plan: _JobPlan) -> None:
    """Show the file an earlier run of this job made; nothing is spoken."""
    _finish(app)
    app.vc_plan = None
    app.vc_progress.configure(value=100)
    app.vc_last_output = str(plan.job.output_path)
    app.vc_last_output_sha256 = plan.job.finished_sha256
    _show_result_buttons(app)
    app.vc_status_var.set(
        _("Done: {audio}s of speech, finished earlier for "
          "this text and voice (nothing was spoken again).",
          audio=f"{plan.job.finished_audio_seconds:.0f}"))


def _confirm_restart(app: Any) -> None:
    """Start over: forget the unfinished job's pieces (or the finished
    file's marker), then start."""
    from core import tts_job, tts_plan

    plan = app.vc_plan
    if (not app.vc_confirm_open or plan is None or plan.job is None
            or getattr(plan.job, "read_error", None)
            or not (plan.resume_done or _finished(plan) or getattr(plan.job, "output_changed", False))):
        return
    # Check the space for the whole job first (the old pieces' space counts
    # as free once they are gone): never delete pieces for a job that then
    # cannot start.
    try:
        held = sum(p.stat().st_size for p in plan.job.parts_dir.glob("piece-*.wav"))
    except OSError as e:
        app.vc_status_var.set(_("Not started: {error}", error=e))
        return
    need = tts_plan.piece_job_need_bytes(plan.estimate) - held
    if _too_big(plan) or not tts_plan.check_disk(plan.estimate, need_bytes=need).ok:
        app.vc_status_var.set(_("Not enough free disk space to start over; the finished "
                                "work is kept."))
        return
    if plan.reference_hashes:
        # Installation, validation and cancellation can still fail. Keep the
        # old pieces until the worker has claimed the job and staged the clips.
        plan.restart_clone = True
        _close_confirm(app)
        _start(app)
        return
    try:
        plan.job.discard()
    except tts_job.JobChanged:
        _confirm_cancelled(app)
        app.vc_status_var.set(_("The selected file changed. Choose it again."))
        return
    except tts_job.JobBusy as e:
        app.vc_status_var.set(_("{error} The finished pieces are kept.", error=e))
        return
    except OSError as e:
        # Reload or removal may have changed the job behind the visible
        # buttons. Require a fresh plan before accepting another decision.
        _confirm_cancelled(app)
        app.vc_status_var.set(_("Not started: {error}", error=e))
        return
    plan.resume_done = 0
    _confirm_start(app)


def _confirm_cancelled(app: Any) -> None:
    _close_confirm(app)
    app.vc_plan = None
    _generate_cancelled(app)


def _measure_speed(app: Any) -> None:
    """Run Kokoro's short measuring run, store it, then refresh the estimate."""
    from core import tts_kokoro, tts_plan

    plan = app.vc_plan
    if not app.vc_confirm_open or plan is None or not _can_measure(plan) or not plan.disk.ok:
        return
    cancel_event = threading.Event()
    app.vc_cancel_event = cancel_event
    app.vc_measuring = True
    app.vc_confirm_measure_btn.configure(state="disabled")
    app.vc_status_var.set(_("Measuring this computer's speed (one time, about 10 seconds)..."))

    def worker() -> None:
        try:
            result = tts_kokoro.measure_speed(cancel_event=cancel_event)
            cal = tts_plan.record_measurement(
                plan.engine, plan.device, plan.version, plan.hardware,
                units=tts_plan.speech_units(tts_plan.CALIBRATION_TEXT),
                audio_seconds=result.audio_seconds,
                compute_seconds=result.elapsed_seconds, source="check")
        except Exception as e:  # noqa: BLE001
            if cancel_event.is_set():
                _post_result(app, lambda: _confirm_cancelled(app))
                return
            logger.exception("Measuring the Kokoro speed failed")
            message = shown_error(e)
            _post_result(app, lambda: _measure_failed(app, plan, message, cancel_event))
            return
        _post_result(app, lambda: _on_measured(app, plan, cal, cancel_event))

    from core._threads import safe_thread
    try:
        safe_thread(worker, name="kokoro-measure")
    except RuntimeError as error:
        _measure_failed(app, plan, shown_error(error), cancel_event)


def _on_measured(app: Any, plan: _JobPlan, cal: Any, cancel_event: threading.Event) -> None:
    from core import tts_plan

    if app.vc_plan is not plan or not app.vc_confirm_open:
        return  # closed meanwhile
    if cancel_event.is_set():  # Cancel pressed as the run finished: still stored, not started
        _confirm_cancelled(app)
        return
    if cal is None:
        _measure_failed(app, plan, _("the check produced too little speech to measure"),
                        cancel_event)
        return
    app.vc_measuring = False
    app.vc_cancel_event = None
    plan.calibration = cal
    plan.estimate = tts_plan.estimate(plan.text, plan.engine, plan.device, cal, plan.speed)
    _check_disk(plan)
    _show_confirm(app)


def _measure_failed(app: Any, plan: _JobPlan, message: str,
                    cancel_event: threading.Event) -> None:
    """Keep the confirm step open with the reference estimate and Start."""
    if app.vc_plan is not plan or not app.vc_confirm_open:
        return
    if cancel_event.is_set():  # Cancel pressed as the run failed
        _confirm_cancelled(app)
        return
    app.vc_measuring = False
    app.vc_cancel_event = None
    plan.measure_failed = True
    _show_confirm(app)
    app.vc_status_var.set(_("Could not measure this computer's speed ({error}); "
                            "the estimate is from a reference computer.", error=message))


def _start(app: Any) -> None:
    plan = app.vc_plan
    if plan.engine != "omnivoice":
        _generate_preset(app, plan.text)
    else:
        _generate_omnivoice(app, plan.text)


def _record_speed(app: Any, result: "dict[str, Any]") -> None:
    """A finished job is the best measurement of this computer: store it as
    the speed figure for its engine and device (runs too short to measure
    are skipped by ``core.tts_plan.record_measurement``)."""
    from core import tts_plan

    plan, app.vc_plan = app.vc_plan, None
    if plan is None:
        return
    # A piece-by-piece run reports what THIS run spoke (a continued job
    # skipped the pieces an earlier run finished).
    units = result.get("units_run", plan.estimate.units)
    audio = result.get("audio_seconds_run", result.get("audio_seconds"))
    try:
        tts_plan.record_measurement(
            plan.engine, plan.device, plan.version, plan.hardware,
            units=float(units or 0.0),
            audio_seconds=float(audio or 0.0),
            compute_seconds=float(result.get("elapsed_seconds") or 0.0),
            speed=plan.speed, source="run")
    except (OSError, TypeError, ValueError):
        logger.exception("Could not store the measured text-to-voice speed")


def _piece_status(voice: "str | None", current: int, total: int,
                  seconds_left: "float | None") -> str:
    """The status line while a job is spoken piece by piece: with ``voice`` (a preset
    voice's name) "Speaking as ...", without it (OmniVoice) "Generating". Whole sentences
    for translators; plural forms by the piece count (both English forms are the same)."""
    from core import tts_plan

    if seconds_left is None:
        if voice is None:
            return ngettext("Generating: piece {current} of {n}...",
                            "Generating: piece {current} of {n}...", total, current=current)
        return ngettext("Speaking as {voice}: piece {current} of {n}...",
                        "Speaking as {voice}: piece {current} of {n}...", total,
                        voice=voice, current=current)
    left = tts_plan.format_duration_range(seconds_left, seconds_left)
    if voice is None:
        return ngettext("Generating: piece {current} of {n}, {time} left...",
                        "Generating: piece {current} of {n}, {time} left...", total,
                        current=current, time=left)
    return ngettext("Speaking as {voice}: piece {current} of {n}, {time} left...",
                    "Speaking as {voice}: piece {current} of {n}, {time} left...", total,
                    voice=voice, current=current, time=left)


def _run_job(app: Any, plan: _JobPlan, speak: Any, cancel_event: threading.Event,
             voice: "str | None", on_joined: Any = None) -> "dict[str, Any]":
    """Speak the unfinished pieces of ``plan.job`` (worker thread) with the
    progress bar and the time left on the status line (``voice``: see
    :func:`_piece_status`); returns the payload for :func:`_generate_done`.
    Raises like ``core.tts_job.run``."""
    from core import tts_job

    job = plan.job
    est = plan.estimate
    # Until the first piece of this job is done: the plan's own figure.
    fallback = None
    if est is not None and est.time_high is not None and est.units > 0:
        fallback = (est.time_low + est.time_high) / 2.0 / est.units

    def on_progress(p: Any) -> None:
        current = min(p.pieces_done + 1, p.pieces_total)
        status = _piece_status(voice, current, p.pieces_total, p.seconds_left)

        def show() -> None:
            app.vc_progress.configure(value=p.fraction * 100)
            app.vc_status_var.set(status)
        app.post_to_main(show)

    result = tts_job.run(job, speak, cancel_event=cancel_event,
                         on_progress=on_progress, fallback_per_unit=fallback,
                         on_joined=on_joined)
    return {"output_path": result.output_path, "audio_seconds": result.audio_seconds,
            "output_sha256": job.finished_sha256,
            "elapsed_seconds": result.compute_seconds_run,
            "units_run": result.units_run, "audio_seconds_run": result.audio_seconds_run,
            "pieces": len(job.pieces)}


def _kept(plan: "_JobPlan | None") -> "tuple[int, int] | None":
    """(finished, total) pieces of a piece-by-piece job, else None."""
    if plan is None or plan.job is None:
        return None
    return len(plan.job.done), len(plan.job.spoken())


def _cap_preview(path: str) -> None:
    from core import synthetic_audio

    with wave.open(path) as src:
        limit = 8 * src.getframerate()
        if src.getnframes() <= limit:
            return
        params = src.getparams()
        pcm = src.readframes(limit)
    with wave.open(path, "wb") as dest:
        dest.setparams(params)
        dest.writeframes(pcm)
    synthetic_audio.tag_wav(path)


def _generate_preset(app: Any, text: str, play_when_done: bool = False,
                     *, selection: bool = False) -> None:
    from core import synthetic_audio, voice_clone

    plan = app.vc_plan
    engine = plan.engine if plan is not None else app.vc_engine_value_var.get()
    model = _preset_engine(engine)
    voice = (model.voice_by_key(plan.settings["voice_key"])
             if plan is not None and plan.settings else _selected_voice(app))
    speed = plan.speed if plan is not None else float(app.vc_speed_var.get() or 1.0)
    _set_busy(app, True)
    cancel_event = threading.Event()
    app.vc_cancel_event = cancel_event
    app.vc_status_var.set(_("Preparing..."))

    def worker() -> None:
        try:
            if selection and not _make_plan(engine, text, speed, None).disk.ok:
                raise OSError(_("Not enough free disk space for this text."))
            if not model.is_downloaded():
                def dl(done: int, total: int) -> None:
                    frac = done / total if total else 0.0
                    _set_progress(app, frac)
                    status = (_("Downloading…") if engine == "tinyava" else
                              _("Downloading the Kokoro voice model (one time): "
                                "{done} / {total} MB",
                                done=f"{done / 1e6:.0f}", total=f"{total / 1e6:.0f}"))
                    app.post_to_main(lambda: app.vc_status_var.set(status))
                model.download(progress_cb=dl, cancel_event=cancel_event)
                app.post_to_main(lambda: _sync_engine(app, match_voice=not selection))
                if cancel_event.is_set():
                    _post_result(app, lambda: _generate_cancelled(app, _kept(plan)))
                    return
                if plan is None:  # Preview has no job plan.
                    ready = _make_plan(engine, text, speed, None)
                else:
                    ready = plan
                    ready.installed = True
                    _replan(ready)
                if not ready.disk.ok:
                    raise OSError(_("Not enough free disk space for this text."))
            if plan is not None and plan.job is not None:
                def speak(piece: str, path: str, on_fraction: Any) -> float:
                    return model.generate(
                        piece, voice.key, path, speed=speed, progress_cb=on_fraction,
                        cancel_event=cancel_event).elapsed_seconds

                payload = _run_job(app, plan, speak, cancel_event, _voice_label(voice))
                _post_result(app, lambda: _generate_done(app, payload))
                return
            hint = _time_hint(plan) if plan is not None else ""
            status = _("Speaking as {voice}... {time}", voice=_voice_label(voice), time=hint).rstrip()
            app.post_to_main(lambda: app.vc_status_var.set(status))
            _set_progress(app, 0.0)
            out = os.path.join(voice_clone.session_work_dir(),
                               f"preview-{uuid.uuid4().hex}.wav" if play_when_done else "output.wav")
            result = model.generate(
                text, voice.key, out, speed=speed,
                progress_cb=lambda f: _set_progress(app, f), cancel_event=cancel_event)
            if selection:
                _cap_preview(out)
                digest = synthetic_audio.sha256_file(out)

                def audition() -> None:
                    if cancel_event.is_set():
                        _generate_cancelled(app)
                        return
                    _finish(app)
                    app.vc_status_var.set(_("Idle."))
                    _play(app, (out, digest))

                _post_result(app, audition)
                return
            payload = {"output_path": result.output_path,
                       "output_sha256": synthetic_audio.sha256_file(result.output_path),
                       "elapsed_seconds": result.elapsed_seconds,
                       "audio_seconds": result.audio_seconds}
            _post_result(app, lambda: _generate_done(app, payload, play=play_when_done))
        except Exception as e:  # noqa: BLE001
            kept = _kept(plan)
            if cancel_event.is_set():
                _post_result(app, lambda: _generate_cancelled(app, kept))
            else:
                logger.exception("%s generation failed", engine)
                message = shown_error(e)  # `e` is unbound once this block exits
                busy = _is_job_busy(e)
                _post_result(app, lambda: _generate_failed(app, message, kept, busy))

    _launch_generation(app, worker, f"{engine}-generate")


def _generate_omnivoice(app: Any, text: str) -> None:
    from core import synthetic_audio, tts_job, voice_clone

    plan = app.vc_plan
    if plan is None or not plan.settings:
        # Not planned (no Generate press): check the controls as they are now.
        if _omni_refused(app):
            _finish(app)
            app.vc_plan = None
            return
        settings = _voice_settings(app, "omnivoice")
    else:
        settings = plan.settings  # checked by _omni_refused at Generate
    mode = settings["mode"]
    consent = bool(settings["consent"])
    samples = list(settings["samples"])
    instruct = settings["instruct"]
    language = settings["language"]
    speed = plan.speed if plan is not None else float(app.vc_speed_var.get() or 1.0)

    _set_busy(app, True)
    if plan is None or plan.job is None:
        # One pass has no progress to show; a job moves the bar per piece.
        app.vc_progress.configure(mode="indeterminate")
        app.vc_progress.start(20)
    cancel_event = threading.Event()
    app.vc_cancel_event = cancel_event
    app.vc_status_var.set(_("Preparing..."))

    def worker() -> None:
        try:
            if not voice_clone.is_available():
                install_status = translate(_OMNI_INSTALL_STATUS)
                app.post_to_main(lambda: app.vc_status_var.set(install_status))
                ok = voice_clone.ensure_installed(
                    log_cb=app.log_threadsafe, cancel_event=cancel_event
                )
                if not ok:
                    if cancel_event.is_set():
                        _post_result(app, lambda: _generate_cancelled(app))
                    else:
                        reason = (
                            refusal_text()
                            if offline.is_offline()
                            else _("Could not download the speech model software.")
                        )
                        _post_result(app, lambda: _generate_failed(app, reason))
                    return

            # Nothing else re-checks cancel_event before generate() below
            # (e.g. during the first `import torch` in default_device()).
            if cancel_event.is_set():
                _post_result(app, lambda: _generate_cancelled(app))
                return

            device = voice_clone.default_device()
            time_high = None
            if plan is not None:
                if not plan.installed or device != plan.device:
                    # Installed just now, or another device than planned:
                    # versions, fingerprint and speed figure change with it.
                    plan.installed = True
                    plan.device = device
                    _replan(plan)
                else:
                    _check_disk(plan)
                if not plan.disk.ok:
                    raise OSError(_("Not enough free disk space for this text."))
                time_high = plan.estimate.time_high
            hint = (_time_hint(plan) if plan is not None else "") or _("time not known yet")
            generating = _("Generating... {time}.", time=hint)
            app.post_to_main(lambda: app.vc_status_var.set(generating))

            _ensure_worker(app)

            if cancel_event.is_set():
                _post_result(app, lambda: _generate_cancelled(app, _kept(plan)))
                return

            loading = _("Loading the speech model (first time this session; "
                        "this may also download ~2GB of model weights -- "
                        "needs internet; a few minutes to over an hour on "
                        "a slow connection)...")

            previous = generating

            def show_loading() -> None:
                nonlocal previous
                previous = app.vc_status_var.get()
                app.vc_status_var.set(loading)

            def _on_model_loading() -> None:
                app.post_to_main(show_loading)

            def _on_model_ready() -> None:
                app.post_to_main(lambda: app.vc_status_var.set(previous))

            if plan is not None and plan.job is not None:
                payload = _run_omnivoice_job(
                    app, plan, samples, consent, device, _on_model_loading,
                    instruct, language, speed, cancel_event, on_model_ready=_on_model_ready)
                _post_result(app, lambda: _generate_done(app, payload))
                return

            work_dir = voice_clone.session_work_dir()
            with tempfile.TemporaryDirectory(dir=work_dir, ignore_cleanup_errors=True) as scratch:
                references = samples
                if plan is not None and plan.reference_hashes:
                    references = tts_job.stage_references(Path(scratch), samples, plan.reference_hashes)
                result = app.vc_worker.generate(
                    text, references, os.path.join(work_dir, "output.wav"),
                    consent_accepted=consent, device=device,
                    reference_hashes=plan.reference_hashes if plan is not None else None,
                    on_model_loading=_on_model_loading, on_model_ready=_on_model_ready,
                    instruct=instruct, language=language, speed=speed,
                    # Generous: 3x the high estimate, never below the default.
                    timeout_s=(time_high or 0.0) * 3,
                )
            result["output_sha256"] = synthetic_audio.sha256_file(result["output_path"])
            _post_result(app, lambda: _generate_done(app, result))
        except Exception as e:  # noqa: BLE001
            kept = _kept(plan)
            if cancel_event.is_set():
                logger.info("Voice-clone generation cancelled")
                _post_result(app, lambda: _generate_cancelled(app, kept))
            else:
                logger.exception("Voice-clone generation failed")
                # Capture the message now, not `e` itself: Python deletes
                # the `except ... as e` name when this block exits (PEP
                # 3110), before post_to_main's queued lambda runs.
                message = (_("The selected file changed. Choose it again.")
                           if isinstance(e, tts_job.ReferenceChanged) else shown_error(e))
                busy = _is_job_busy(e)
                changed_reference = isinstance(e, tts_job.ReferenceChanged)

                def failed() -> None:
                    if changed_reference and vars(app).get("vc_consent_var") is not None:
                        _reset_consent(app)
                    _generate_failed(app, message, kept, busy)

                _post_result(app, failed)

    _launch_generation(app, worker, "voice-clone-generate")


def _run_omnivoice_job(app: Any, plan: _JobPlan, samples: "list[str]", consent: bool,
                       device: str, on_model_loading: Any, instruct: str, language: str,
                       speed: float, cancel_event: threading.Event,
                       on_model_ready: Any = None) -> "dict[str, Any]":
    """One worker call per piece (worker thread). The voice comes from the
    same reference clips in every piece; the consent record is written once,
    for the joined file the user gets, not for each piece. The clips are
    copied into the job's folder first and used from there, so a later run
    (after a restart, or once the originals are moved or swept) continues
    with exactly the same voice, and the consent record names files that
    still exist."""
    from core import synthetic_audio, tts_plan, voice_clone

    def speak(piece: str, path: str, _on_fraction: Any) -> float:
        est = tts_plan.estimate(piece, plan.engine, plan.device, plan.calibration, speed)
        result = app.vc_worker.generate(
            piece, samples, path, consent_accepted=consent, device=device,
            reference_hashes=plan.job.reference_hashes,
            on_model_loading=on_model_loading, on_model_ready=on_model_ready, instruct=instruct,
            language=language, speed=speed,
            # Generous: 3x the piece's high estimate, never below the default.
            timeout_s=(est.time_high or 0.0) * 3, consent_record=False)
        return float(result.get("elapsed_seconds") or 0.0)

    warning: list[str] = []

    def record_consent(output: Path) -> None:
        # Before the job is marked finished: a crash here leaves the job
        # unfinished, so the next run joins again and writes the record.
        try:
            synthetic_audio.append_consent_record(
                output, samples[:voice_clone.MAX_REFERENCE_SAMPLES],
                consent_accepted=consent, engine="omnivoice",
                reference_hashes=plan.job.reference_hashes[:voice_clone.MAX_REFERENCE_SAMPLES])
        except OSError as e:
            # The joined file is finished and tagged; report, never discard it.
            logger.exception("Could not write the voice-clone consent record")
            warning.append(f"The local consent record could not be saved: {e}")

    # Hold the same job claim through staging, speech and the consent record.
    with plan.job.clone_session(samples, plan.restart_clone, cancel_event) as samples:
        payload = _run_job(app, plan, speak, cancel_event, None,
                           on_joined=record_consent if samples else None)
    if warning:
        payload["warning"] = warning[0]
    return payload


def _ensure_worker(app: Any) -> None:
    """Start a voice-clone worker unless one is running (generate thread).

    A worker that was just cancelled may still be dying: Generate is enabled
    again at once, but its process lives until it obeys the shutdown or is
    killed. Wait for it first so two speech models never sit in memory side
    by side.
    """
    old = app.vc_worker
    if old is not None and old.is_running():
        return
    if old is not None and not old.wait_for_exit():
        from app.services.voice_clone_service import VoiceCloneWorkerError
        raise VoiceCloneWorkerError(
            _("The previous voice-clone worker is still stopping; try again in a moment."))
    from app.services.voice_clone_service import VoiceCloneWorker
    worker = VoiceCloneWorker(app.entry_file, log=app.log_threadsafe)
    cancel = getattr(app, "vc_cancel_event", None)
    if cancel is not None and cancel.is_set():
        return
    app.vc_worker = worker
    try:
        worker.start()
    except RuntimeError:
        # The process can exist even if its reader thread failed to start.
        worker.stop()
        raise
    if app.vc_worker is not worker or (cancel is not None and cancel.is_set()):
        worker.stop()


def _finish(app: Any) -> None:
    _set_busy(app, False)
    app.vc_cancel_event = None
    for path, issue, digest in vars(app).pop("vc_deferred_samples", []):
        _finish_adding_sample(app, path, issue, digest)
    try:
        app.vc_progress.stop()
        app.vc_progress.configure(mode="determinate")
    except Exception:  # noqa: BLE001
        pass


def _generate_done(app: Any, result: dict[str, Any], play: bool = False) -> None:
    _finish(app)
    app.vc_progress.configure(value=100)
    app.vc_last_output = result.get("output_path") or None
    app.vc_last_output_sha256 = result.get("output_sha256")
    if app.vc_last_output:
        _show_result_buttons(app)
    elapsed = result.get("elapsed_seconds") or 0.0
    audio = result.get("audio_seconds") or 0.0
    audio_s, elapsed_s = f"{audio:.0f}", f"{elapsed:.0f}"
    if "units_run" in result:  # piece by piece: a continued job spoke only part of it now
        status = _("Done: {audio}s of speech; this run took {elapsed}s.",
                   audio=audio_s, elapsed=elapsed_s)
    else:
        status = (_("Done: {audio}s of speech in {elapsed}s.", audio=audio_s, elapsed=elapsed_s)
                  if audio else _("Done in {elapsed}s.", elapsed=elapsed_s))
    warning = result.get("warning") or ""
    if warning:
        status += " " + _("Warning: the consent record was not saved (see the log).")
    app.vc_status_var.set(display(status))
    app.log(f"Text to voice finished: {app.vc_last_output}")
    if warning:
        app.log(warning)
    _record_speed(app, result)
    if play:
        _play(app)


def _kept_text(kept: "tuple[int, int] | None") -> str:
    if not kept or not kept[0]:
        return ""
    # Both English forms are the same text as before; other languages get real plural forms.
    return " " + ngettext(
        "{done} of {n} pieces are kept: press Generate with the same text and voice to continue.",
        "{done} of {n} pieces are kept: press Generate with the same text and voice to continue.",
        kept[1], done=kept[0])


def _is_job_busy(e: BaseException) -> bool:
    from core import tts_job
    return isinstance(e, tts_job.JobBusy)


def _generate_failed(app: Any, message: str,
                     kept: "tuple[int, int] | None" = None, busy: bool = False) -> None:
    _finish(app)
    app.vc_plan = None
    if busy:  # another app window runs this job: nothing failed here
        app.vc_status_var.set(_("Not started: {error}", error=message))
        show_error(app, _("Running in another window"), message)
        return
    app.vc_status_var.set(display(_("Failed.") + _kept_text(kept)))
    show_error(
        app, _("Generation failed"), message,
        detail=display(
            _("If this looks like a network or download problem, check your "
              "internet connection, then click Generate again to retry.")
            + (" " + _("The finished pieces are kept; the same text and voice "
                       "continue from there.") if kept and kept[0] else "")
        ),
    )


def _generate_cancelled(app: Any, kept: "tuple[int, int] | None" = None) -> None:
    _finish(app)
    app.vc_plan = None
    app.vc_status_var.set(display(_("Cancelled.") + _kept_text(kept)))


def _cancel_generate(app: Any) -> None:
    cancel_event = getattr(app, "vc_cancel_event", None)
    if cancel_event is not None:
        cancel_event.set()
    if getattr(app, "vc_planning", False):
        # Nothing runs yet; the plan sees the event and cancels. A loaded
        # OmniVoice worker from an earlier job stays loaded for the next one.
        app.vc_cancel_btn.configure(state="disabled")
        return
    if getattr(app, "vc_confirm_open", False):
        if app.vc_measuring:
            # The measuring run stops at its next sentence, then closes the step.
            app.vc_confirm_cancel_btn.configure(state="disabled")
            app.vc_cancel_btn.configure(state="disabled")
        else:
            _confirm_cancelled(app)
        return
    app.vc_cancel_btn.configure(state="disabled")
    if app.vc_engine_value_var.get() != "omnivoice":
        return  # in-process generation watches the cancellation event
    worker = getattr(app, "vc_worker", None)
    if worker is None or not worker.is_running():
        return

    def worker_stop() -> None:
        try:
            worker.stop()
        except Exception:  # noqa: BLE001
            logger.exception("Voice-clone generation stop failed")

    threading.Thread(target=worker_stop, name="voice-clone-stop", daemon=True).start()


def _play(app: Any, preview: tuple[str, str] | None = None) -> None:
    from core import synthetic_audio
    from core._threads import safe_thread

    path = preview[0] if preview else app.vc_last_output
    if not path or not os.path.isfile(path):
        return
    expected = preview[1] if preview else getattr(app, "vc_last_output_sha256", None)
    request = app.vc_play_request = object()

    def done(error: BaseException | None) -> None:
        if error is not None:
            show_error(app, _("Could not play the result"), str(error))

    if not expected:
        open_async(path, app, done)
        return

    def check_take() -> None:
        # A long recording is expensive to hash. Keep that work off Tk and
        # check the name again if a delayed callback finally reaches the UI.
        try:
            before = os.stat(path)
            matches = synthetic_audio.sha256_file(path) == expected
        except OSError as exc:
            app.post_to_main(lambda error=exc: done(error))
            return

        def play_checked() -> None:
            if app.vc_play_request is not request:
                return
            if not preview and (app.vc_last_output != path or app.vc_last_output_sha256 != expected):
                return
            try:
                now = os.stat(path)
                if (not matches or not os.path.samestat(before, now)
                        or now.st_size != before.st_size or now.st_mtime_ns != before.st_mtime_ns):
                    raise OSError(_("The selected file changed. Choose it again."))
            except OSError as exc:
                done(exc)
                return
            open_async(path, app, done)

        app.post_to_main(play_checked)

    safe_thread(check_take, name="voice-check-playback")


def _save(app: Any) -> None:
    import shutil
    from core import synthetic_audio
    from core._checkpoint import _strict_sync
    from core.convert import _install_new_output

    path = app.vc_last_output
    expected = getattr(app, "vc_last_output_sha256", None)
    if not path:
        return
    if not os.path.isfile(path):
        show_error(app, _("File missing"), f"{path}\n\n→ " + _("Generate speech"))
        return
    dest = filedialog.asksaveasfilename(
        parent=app, title=_("Save generated speech"),
        defaultextension=".wav",
        filetypes=[(_("WAV audio"), "*.wav"), (_("All files"), "*.*")],
        initialfile="speech.wav",
    )
    if not dest:
        return
    staging = None
    try:
        try:
            previous = os.lstat(dest)
        except FileNotFoundError:
            previous = None
        # A failed copy must not truncate an earlier export at the chosen path.
        fd, staging = tempfile.mkstemp(
            prefix=".voice-save-", suffix=".tmp",
            dir=os.path.dirname(os.path.abspath(dest)),
        )
        os.close(fd)
        shutil.copyfile(path, staging)
        with open(staging, "r+b") as saved:
            _strict_sync(saved)
        if expected and synthetic_audio.sha256_file(staging) != expected:
            raise OSError(_("The selected file changed. Choose it again."))
        if previous is None:
            if _install_new_output(staging, dest):
                staging = None
        else:
            current = os.lstat(dest)
            if (not os.path.samestat(previous, current)
                    or previous.st_mtime_ns != current.st_mtime_ns
                    or previous.st_size != current.st_size):
                raise FileExistsError(dest)
            os.replace(staging, dest)
            staging = None
    except OSError as e:
        show_error(app, _("Could not save the file"), str(e))
        return
    finally:
        if staging is not None:
            try:
                os.unlink(staging)
            except FileNotFoundError:
                pass
            except OSError:
                logger.exception("Could not remove staged voice export")
    app.log(for_person(_("Saved {name}", name=str(dest)), detail=f"Voice-clone result saved to {dest}"))


def stop_voice_clone_worker(app: Any) -> None:
    """Tear down on committed app exit, without re-arming UI callbacks.

    Safe when nothing is running; live capture keeps its ownership reference.
    """
    after_id = getattr(app, "vc_recording_after_id", None)
    if after_id is not None:
        try:
            app.after_cancel(after_id)
        except Exception:  # noqa: BLE001
            pass
        app.vc_recording_after_id = None
    # An in-flight on-demand install (~2GB) is cooperatively cancellable
    # via this event (see core.optional_deps.install), but it runs as a
    # plain subprocess inside the generate worker THREAD above, not the
    # VoiceCloneWorker subprocess below -- signal it here too so closing
    # mid-install has a chance to abort the pip subprocess and clean up
    # its staging dir, instead of leaving it running unobserved.
    cancel_event = getattr(app, "vc_cancel_event", None)
    if cancel_event is not None:
        cancel_event.set()
    worker = getattr(app, "vc_worker", None)
    if worker is not None:
        try:
            worker.stop()
        except Exception:  # noqa: BLE001
            logger.exception("Voice-clone worker teardown failed")
    app.vc_worker = None
    for pending in vars(app).pop("vc_pending_recordings", {}).values():
        pending.release_interrupted_reference()
    recorder = getattr(app, "vc_recorder", None)
    if recorder is not None:
        result = getattr(app, "vc_recording_stop", None)
        if result is not None:
            app.vc_recording_stop = None
            result.add_done_callback(lambda _: recorder.release_interrupted_reference())
            return
        if not getattr(app, "vc_recording_stopping", False):
            app.vc_recording_stopping = True
            try:
                if getattr(recorder, "recover_reference", False):
                    recorder.stop(interrupted=True)
                else:
                    recorder.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Voice-clone recorder teardown failed")
        if not recorder.is_running():
            if getattr(recorder, "recover_reference", False):
                recorder.release_interrupted_reference()
            app.vc_recorder = None
            app.vc_recording_stopping = False
