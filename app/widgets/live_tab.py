"""The Live tab — transcribe a microphone or the system audio as it plays.

Kept out of ``tabs.py`` (already ~1100 lines) but follows the same
contract: ``build_live_tab(app, parent)`` assigns its widgets and vars
onto the ``App`` instance.

Threading, which is the whole trick here:

  * ``core.live.LiveSession`` captures on the recorder's thread and
    transcribes on its own consumer thread. Neither touches a widget.
  * Everything reaches the UI through ``session.drain_events()``, polled
    from an ``after()`` loop on the Tk main thread — the same pattern the
    rest of this app uses for worker/download events.
  * Start/Stop do subprocess work (spawning a worker, loading a ~3 GB
    model), so they run off-thread and report back via
    ``app.post_to_main``. Doing them inline would freeze the window for
    the entire model load.
"""
from __future__ import annotations

import importlib
import logging
import math
import os
import queue
import stat
import sys
import threading
import time
import tkinter as tk
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from app import mac_permissions, rtl_layout, rtl_shaping
from app.dialogs import viewer_exports
from app.dialogs.mac_permission import show_mic_notice
from app.domain.log_line import font_warning, for_details, for_person
from app.dpi import scaled
from app.i18n import N_, _, display, ngettext, pgettext, plain, translate
from app.model_text import localize_model_label, localize_size_text
from app.theme import script_fonts, tokens
from app.widgets import live_speakers
from app.widgets.caption_window import CaptionWindow, display_line
from app.widgets.disclosure import Disclosure
from app.widgets.error_dialog import show_error
from app.widgets.reading_text import ReadingText, begins_rtl
from app.widgets.tabs import translated_choice_var
from app.widgets.tooltip import help_icon, section_labelframe
from app.widgets.wrap_row import WrapRow, wrap_to_width
from core import corrections, distribution, recording_recovery
from core.writers.base import is_rtl_text, replace_lone_surrogates
from core.keep_awake import keep_awake
from core.verified_download import replace_with_retry

logger = logging.getLogger(__name__)

_POLL_MS = 200

# Stored in live_source_var in English (compared below); the combobox shows them translated.
_SOURCE_MIC = N_("Microphone")
_SOURCE_SYSTEM = N_("System audio (what you hear)")
_SOURCE_DUAL = N_("Microphone + computer sound")
_SOURCE_MODES = {_SOURCE_MIC: "mic", _SOURCE_SYSTEM: "loopback", _SOURCE_DUAL: "dual"}
# The device list's first entry; not a device name, so it is translated where it is shown.
_DEFAULT_DEVICE = N_("Default input device")

# Keys that never modify text -- letting these through even while the
# transcript is "read-only" keeps navigation and selection-extend working
# (Ctrl+arrow / Ctrl+Home too: the modifier does not matter for these).
# Not Tab: the Text class binding inserts a tab character.
_NAV_KEYSYMS = frozenset((
    "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
    "Meta_L", "Meta_R", "Super_L", "Super_R", "Escape",
))
# With a copy modifier held, only these pass: copy (C, Insert) and select
# all (A, slash). A blanket "any Ctrl combo" let Ctrl+V paste, Ctrl+X cut
# and the Text class's Ctrl+H / Ctrl+D / Ctrl+K / Ctrl+T / Ctrl+O edits in.
_COPY_KEYSYMS = frozenset(("c", "C", "a", "A", "Insert", "slash"))
_CONTROL_MASK = 0x4  # Tk Event.state bit for the Control modifier
# Command on macOS (Tk aqua reports it as Mod1). On Windows and X11 this
# bit is Num Lock / Alt, so it only counts as a copy modifier on macOS.
_COMMAND_MASK = 0x8
# Text-changing virtual events (menus, Shift+Insert, Shift+Delete, ...).
_EDIT_VIRTUAL_EVENTS = ("<<Paste>>", "<<PasteSelection>>", "<<Cut>>",
                        "<<Clear>>", "<<Undo>>", "<<Redo>>")


# Windows virtual-key codes of A, C and Insert. With a non-Latin keyboard
# layout (Persian, Russian, ...) Tk reports the layout's letter as the
# keysym, so Ctrl+C is recognised by the physical key instead.
_WIN_COPY_KEYCODES = frozenset((65, 67, 45))


def _blocks_edit(keysym: str, state: "int | str",
                 platform: str | None = None, keycode: int = 0) -> bool:
    """True if a keypress with this keysym/modifier-state should be
    swallowed to stop it from typing into a "read-only but selectable"
    Text widget. Navigation keys, copy and select-all pass through
    (Ctrl, or Command on macOS); everything else is blocked.
    """
    if keysym in _NAV_KEYSYMS:
        return False
    if isinstance(state, int):
        plat = platform or sys.platform
        mask = _CONTROL_MASK
        if plat == "darwin":
            mask |= _COMMAND_MASK
        if state & mask:
            if keysym in _COPY_KEYSYMS:
                return False
            if plat == "win32" and keycode in _WIN_COPY_KEYCODES:
                return False
    return True


def _make_readonly_but_selectable(text: tk.Text) -> None:
    """Keep *text* mouse-selectable and copyable without letting the user
    type into it -- a plain ``state="disabled"`` Text widget blocks mouse
    drag-selection entirely, not just editing, which was a real reported
    complaint (a transcript a user cannot select-and-copy by dragging).
    Programmatic ``insert``/``delete`` (this module's own ``_append``/
    ``_clear``) are unaffected; only user keystrokes are filtered.
    """
    def _filter_key(event: "tk.Event[tk.Text]") -> str | None:
        keycode = event.keycode if isinstance(event.keycode, int) else 0
        return "break" if _blocks_edit(event.keysym, event.state,
                                       keycode=keycode) else None

    text.bind("<Key>", _filter_key)
    for virtual in _EDIT_VIRTUAL_EVENTS:
        text.bind(virtual, lambda _e: "break")


_MODEL_AUTO = N_("Automatic (fast enough for this computer)")
_MODEL_MAIN = N_("Same as the Transcribe tab")

_MISSING_FG = tokens.TEXT_MISSING
_MODEL_MISSING_STYLE = "LiveModelMissing.TMenubutton"
_MODEL_READY_STYLE = "LiveModelReady.TMenubutton"


def _live_model_choices(app: Any) -> list[tuple[str, str]]:
    """``[(label, live_model value), ...]`` for the Model picker.

    The labels are what the picker shows (translated); the values are what the config
    stores, so a translated label never reaches ``live_model``.
    """
    out = [(translate(_MODEL_AUTO), "auto"), (translate(_MODEL_MAIN), "main")]
    try:
        from core.model_manager import MODEL_REGISTRY, catalog_models

        for slug, label in catalog_models(app.app_config):
            # Custom names can differ only after the dash. Keep them intact.
            if slug in MODEL_REGISTRY:
                localized = localize_model_label(app.app_config, slug, label)
                name, separator, details = localized.partition(" · ")
                if separator:
                    label = _("{model} · {details}", model=name, details=display(details))
            out.append((label, slug))
    except Exception:  # noqa: BLE001
        logger.debug("Could not list models for the Live tab", exc_info=True)
    return out


def _selected_live_value(app: Any) -> str:
    return dict(_live_model_choices(app)).get(app.live_model_var.get(), "auto")


def _is_catalog_slug(value: str) -> bool:
    from core.live_model import LIVE_AUTO, LIVE_MAIN

    return value not in (LIVE_AUTO, LIVE_MAIN)


def _slug_downloaded(app: Any, slug: str, *, main: bool = False) -> bool:
    try:
        from core.model_manager import model_downloaded, selected_model_downloaded

        # Catalog choices always download faster-whisper weights. Only an
        # offer to use the main model inherits the Transcribe engine.
        if main:
            return selected_model_downloaded(app.app_config)
        config = {**app.app_config, "transcribe_backend": "faster_whisper"}
        return model_downloaded(config, slug)
    except Exception:  # noqa: BLE001
        return False


def _rebuild_model_menu(app: Any) -> None:
    """Refill the Model menu: downloaded models bold, missing ones greyed.

    A native Tk menu (not a Combobox) because only a menu can style each
    entry on its own -- that per-entry styling is how "already on this
    computer" shows at a glance.
    """
    import tkinter.font as tkfont

    menu = app.live_model_menu
    menu.delete(0, "end")
    for child in menu.winfo_children():
        child.destroy()
    bold = tkfont.nametofont("TkMenuFont").copy()
    bold.configure(weight="bold")
    app._live_model_bold_font = bold  # keep a reference; Tk fonts are GC'd
    from core.model_manager import is_english_only

    choices = _live_model_choices(app)
    limit = len(choices)
    if menu.tk.call("tk", "windowingsystem") == "x11":
        # X11 posts tall menus below the screen without scroll arrows.
        row = bold.metrics("linespace") + scaled(menu, 9)
        limit = max(6, (menu.winfo_screenheight() - scaled(menu, 80)) // row)
    for index, (label, value) in enumerate(choices):
        if index and index % limit == 0:
            more = tk.Menu(menu, tearoff=0)
            menu.add_cascade(label=_("More options"), menu=more)
            menu = more
        kwargs: dict[str, Any] = {}
        shown = label
        if _is_catalog_slug(value):
            # Localized built-in labels already include the model language.
            from app.i18n import current_language
            from core.model_manager import MODEL_REGISTRY

            english_only = (current_language() == "en" or value not in MODEL_REGISTRY) and (
                bool(is_english_only(app.app_config, value)) and "English-only" not in label)
            downloaded = _slug_downloaded(app, value)
            if downloaded:
                kwargs["font"] = bold
            else:
                kwargs["foreground"] = tokens.themed(_MISSING_FG)
            if english_only and not downloaded:
                shown = _("{model}   (English-only)   (not downloaded)", model=label)
            elif english_only:
                shown = _("{model}   (English-only)", model=label)
            elif not downloaded:
                shown = _("{model}   (not downloaded)", model=label)
        menu.add_radiobutton(
            label=shown, value=label, variable=app.live_model_var,
            command=lambda: _on_live_model_selected(app), **kwargs,
        )
        if value == "main":
            menu.add_separator()


def _configure_model_styles(app: Any, widget: tk.Misc) -> None:
    """The model picker's two styles. ttk styles belong to a theme, so this runs again after
    every theme switch (``apply_theme``)."""
    import tkinter.font as tkfont

    style = ttk.Style(widget)
    style.configure(_MODEL_MISSING_STYLE, foreground=tokens.themed(_MISSING_FG))
    try:  # sv_ttk's body font, so the bold label matches the comboboxes
        app._live_model_btn_font = tkfont.nametofont("SunValleyBodyFont").copy()
    except tk.TclError:
        app._live_model_btn_font = tkfont.nametofont("TkTextFont").copy()
    app._live_model_btn_font.configure(weight="bold")
    style.configure(_MODEL_READY_STYLE, font=app._live_model_btn_font)


def apply_theme(app: Any) -> None:
    """After a theme switch: the picker's styles for the new theme and its menu entries in the
    new theme's colours (menu entries are not widgets, the theme walker does not reach them)."""
    _configure_model_styles(app, app.live_model_btn)
    _rebuild_model_menu(app)


def _refresh_model_status(app: Any) -> None:
    """Grey the picker + show "Download" only for a model not on disk."""
    value = _selected_live_value(app)
    missing = _is_catalog_slug(value) and not _slug_downloaded(app, value)
    try:
        app.live_model_btn.configure(
            text=app.live_model_var.get(),
            style=(_MODEL_MISSING_STYLE if missing else _MODEL_READY_STYLE),
        )
        if missing or getattr(app, "_live_model_downloading", False):
            app.live_model_dl_btn.grid()
        else:
            app.live_model_dl_btn.grid_remove()
            app.live_model_dl_var.set("")
    except Exception:  # noqa: BLE001
        logger.debug("Could not refresh the live model status", exc_info=True)


def _download_live_model(app: Any) -> None:
    """Download the selected catalog model from the tab (worker thread)."""
    value = _selected_live_value(app)
    if not _is_catalog_slug(value) or getattr(app, "_live_model_downloading", False):
        return
    from core import live_model as _lm

    model_cfg = _lm.live_model_config(app.app_config, value)
    if model_cfg is None:
        return
    app._live_model_downloading = True
    app.live_model_dl_btn.configure(state="disabled", text=_("Downloading\u2026"))
    app.live_model_dl_var.set(_("Starting\u2026"))
    app.live_start_btn.configure(state="disabled")
    ticket = app._live_download_ticket = object()
    completion: list[str | None] = []

    def settle() -> None:
        if app._live_download_ticket is not ticket or getattr(app, "_closing", False):
            return
        if not completion:
            app.after(_POLL_MS, settle)
            return
        app._live_download_ticket = None
        _download_finished(app, value, completion[0])

    def progress(payload: dict[str, Any]) -> None:
        pct = payload.get("percent")
        detail = payload.get("detail") or payload.get("status") or ""
        text = f"{pct}% \u2014 {detail}" if isinstance(pct, int) and pct else str(detail)
        def update() -> None:
            if app._live_download_ticket is ticket:
                app.live_model_dl_var.set(text)
        app.post_to_main(update)

    def worker() -> None:
        error: str | None = None
        try:
            from core.model_manager import ensure_model

            ensure_model(model_cfg, progress_cb=progress)
        except Exception as e:  # noqa: BLE001
            logger.exception("Live model download failed")
            error = str(e)
        completion.append(error)
        app.post_to_main(settle)

    import threading

    try:
        threading.Thread(target=worker, name="live-model-download", daemon=True).start()
    except RuntimeError as error:
        completion.append(str(error))
        settle()
        return
    if hasattr(app, "after"):
        app.after(_POLL_MS, settle)


def _download_finished(app: Any, slug: str, error: str | None) -> None:
    app._live_model_downloading = False
    try:
        app.live_model_dl_btn.configure(state="normal", text=pgettext("button", "Download"))
        if getattr(app, "live_session", None) is None and not getattr(app, "_live_scanning", False):
            app.live_start_btn.configure(state="normal")
    except Exception:  # noqa: BLE001
        logger.debug("Could not reset the download button", exc_info=True)
    if error is not None:
        app.live_model_dl_var.set(_("Download failed."))
        show_error(app, _("Could not download the model"),
                   _("The '{model}' model could not be downloaded.", model=slug), detail=error)
    else:
        app.log(f"Live: downloaded the '{slug}' model.")
    _rebuild_model_menu(app)
    _refresh_model_status(app)
    if slug in ("base", "tiny") and hasattr(app, "live_drafts_check"):
        _check_drafts(app, refreshed=True)


def _on_keep_toggled(app: Any) -> None:
    live_speakers.sync(app)
    value = bool(app.live_keep_var.get())
    if bool(app.app_config.get("live_keep_recording", False)) == value:
        return
    app.app_config["live_keep_recording"] = value
    from core.config import save_config

    try:
        save_config(app.app_config)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save the Live tab keep-audio choice")


def _keep_recording(app: Any) -> bool:
    try:
        return bool(app.live_keep_var.get())
    except Exception:  # noqa: BLE001
        return bool(app.app_config.get("live_keep_recording", False))


def _live_log(app: Any) -> Callable[[str], None]:
    """A log callable that is safe from any thread.

    The live worker's reader thread logs (language lock, worker output),
    and ``app.log`` writes a Tk Text widget, which only the Tk thread may
    touch.
    """
    threadsafe = getattr(app, "log_threadsafe", None)

    def post(msg: str) -> None:
        if callable(threadsafe):
            threadsafe(msg)
        else:
            app.post_to_main(lambda: app.log(msg))

    return post


def _on_live_model_selected(app: Any) -> None:
    _refresh_model_status(app)
    value = _selected_live_value(app)
    if app.app_config.get("live_model") == value:
        return
    app.app_config["live_model"] = value
    if hasattr(app, "live_drafts_check"):
        _check_drafts(app)
    from core.config import save_config

    try:
        save_config(app.app_config)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save the Live tab model choice")
    _check_model_language(app)


# ------------------------------------------- English-only model guard


def _live_device(config: dict[str, Any]) -> str:
    try:
        from core.hardware_probe import query

        request = {key: config.get(key) for key in ("device", "compute_type")}
        return str(query("device", request=request).get("device") or "cpu")
    except Exception:  # noqa: BLE001
        return "cpu"


def _draft_hint(app: Any, status: str) -> None:
    hint = app.live_draft_hint
    if status == "unsupported":
        text = _("Drafts need one sound source, Faster-Whisper and an NVIDIA graphics card.")
    elif status == "cores":
        text = _("This computer is too slow for drafts.")
    elif status == "missing":
        text = _("Drafts need Base or Tiny.")
    elif status == "busy":
        text = _("Drafts off. Computer busy.")
    elif status == "offline":
        text = _("Not downloaded yet, and Work offline is on: turn it off to download this model.")
    elif status == "failed":
        text = _("Drafts unavailable.")
    else:
        text = ""
    try:
        if hint.cget("text") != text:
            hint.configure(text=text)
            if text:
                hint.grid()
            else:
                hint.grid_remove()
    except Exception:
        logger.debug("Could not refresh draft status")


def _check_drafts(app: Any, *, refreshed: bool = False) -> None:
    """Check on showing More options. Start never waits for a draft probe."""
    from core import live_draft

    if getattr(app, "_live_drafts_running", False):
        return
    check = app.live_drafts_check
    cfg = dict(app.app_config)
    check.configure(state="disabled")
    if app.live_source_var.get() == _SOURCE_DUAL:
        app._live_draft_probe = None
        _draft_hint(app, "unsupported")
        return
    if getattr(app, "_live_draft_probe", None) is not None:
        if refreshed:
            app._live_draft_recheck = True
        return
    app._live_draft_recheck = False
    app._live_draft_probe = cfg
    result: list[str] = []

    def probe() -> None:
        try:
            main = cfg.get("live_model") in ("main", "auto")
            if ((main and cfg.get("transcribe_backend", "faster_whisper") != "faster_whisper")
                    or _live_device(cfg) != "cuda"):
                result.append("unsupported")
            elif not live_draft.enough_cores():
                result.append("cores")
            elif not live_draft.installed_model(cfg):
                result.append("missing" if live_draft.draft_config(cfg, "tiny") else "failed")
            else:
                result.append("")
        except Exception:
            result.append("failed")

    def settle() -> None:
        if (getattr(app, "_closing", False) or app._live_draft_probe is not cfg
                or app.live_drafts_check is not check or not check.winfo_exists()):
            return
        if not result:
            app.after(_POLL_MS, settle)
            return
        app._live_draft_probe = None
        if app._live_draft_recheck or any(cfg.get(k) != app.app_config.get(k) for k in (
                "device", "compute_type", "transcribe_backend", "live_model", "hub_folder", "model_catalog")):
            _check_drafts(app)
            return
        status = app._live_draft_status = result[0]
        _draft_hint(app, "" if status == "missing" and not app.live_drafts_var.get() else status)
        if status in ("", "missing"):
            check.configure(state="normal")

    try:
        threading.Thread(target=probe, name="live-draft-check", daemon=True).start()
    except RuntimeError:
        result.append("failed")
    settle()


def _toggle_drafts(app: Any) -> None:
    from tkinter import messagebox
    from app.dialogs.model_download import ModelDownloadDialog
    from core import offline

    value = app.live_drafts_var.get()
    if value and app._live_draft_status:
        app.live_drafts_var.set(False)
        if app._live_draft_status != "missing":
            return
        _draft_hint(app, "missing")
        if offline.is_offline():
            _draft_hint(app, "offline")
            return
        # Don't claim main-model queue continuations during this optional download.
        app._model_question_open = True
        try:
            if not messagebox.askyesno(_("Show words as I speak"), _("Download Tiny (about 75 MB)?"),
                                       parent=app, default="no") or _exit_in_progress(app):
                return
            dialog = ModelDownloadDialog(app, draft=True)
            app.wait_window(dialog)
        finally:
            app._model_question_open = False
        if _exit_in_progress(app) or not dialog.success:
            return
        app._live_draft_status = ""
        app.live_drafts_var.set(True)
        _rebuild_model_menu(app)
        _refresh_model_status(app)
    app.app_config["live_drafts"] = value
    _save_config(app)
    _draft_hint(app, "")


def _english_only_slug(app: Any, language: str | None, device: str) -> str | None:
    """Return the incompatible model for a known or hypothetical device."""
    from core import live_model as _lm
    from core.model_manager import english_only_mismatch

    if (language or "").strip().lower() == "en":
        return None
    config = app.app_config
    if (_lm.resolve_live_slug(config, language, device) is None
            and config.get("transcribe_backend") in ("nvidia_asr", "whisper_cpp")):
        return None
    slug = _lm.effective_live_slug(config, language, device)
    if not english_only_mismatch(config, slug, language):
        return None
    if (slug, language or "") in getattr(app, "_live_en_only_kept", set()):
        return None
    return slug


def _english_only_pair(
    app: Any, language: str | None, device: str,
) -> tuple[str, str, str, str] | None:
    from core.live_model import live_alternative

    slug = _english_only_slug(app, language, device)
    if slug is None:
        return None
    alt_value, alt_slug = live_alternative(app.app_config, language, device, slug)
    return slug, alt_value, alt_slug, device


def _english_only_prompt(
    app: Any, slug: str, alt_value: str, alt_slug: str, device: str
) -> Any:
    from app.dialogs.english_only_model import EnglishOnlyPrompt
    from core.live_model import LIVE_MAIN
    from core.model_manager import approx_download_size_text

    from app.domain.languages import subtitle_language_label

    name = (app.live_lang_var.get() or "").strip()  # the stored value, always English
    language = "" if name.lower() == "auto" else subtitle_language_label(name)
    # Whole sentences for "a named language" and "other languages" (auto-detect), so a
    # translation never has to fit a translated phrase into another sentence.
    if alt_value == LIVE_MAIN:
        reason = (_("It is the Transcribe tab's model: it understands {language}, "
                    "and your graphics card runs it fast enough for live text.", language=language)
                  if language else
                  _("It is the Transcribe tab's model: it understands other languages, "
                    "and your graphics card runs it fast enough for live text."))
    elif device == "cpu":
        reason = (_("It understands {language} and still keeps up with live "
                    "speech on this computer.", language=language)
                  if language else
                  _("It understands other languages and still keeps up with live "
                    "speech on this computer."))
    else:
        reason = (_("About the same size and speed, and it understands {language}.",
                    language=language)
                  if language else
                  _("About the same size and speed, and it understands other languages."))
    return EnglishOnlyPrompt(
        model=slug, language=language, alternative=alt_slug, reason=reason,
        size_text=localize_size_text(approx_download_size_text(app.app_config, alt_slug)),
        downloaded=_slug_downloaded(app, alt_slug, main=alt_value == LIVE_MAIN),
    )


def _switch_live_model(app: Any, value: str) -> bool:
    label = next((lbl for lbl, v in _live_model_choices(app) if v == value), None)
    if label is None:
        return False
    app.live_model_var.set(label)
    _on_live_model_selected(app)
    return True


def _reveal_options(app: Any) -> None:
    """Open "More options" for this session: a device or model has to be picked there."""
    more = getattr(app, "live_more_options", None)
    if more is not None:
        more.set_open(True, remember=False)
        more.update_idletasks()


def _open_model_menu(app: Any) -> None:
    btn = app.live_model_btn
    _reveal_options(app)
    try:
        app.live_model_menu.post(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
    except tk.TclError:
        logger.debug("Could not open the Live model menu", exc_info=True)


def _exit_in_progress(app: Any) -> bool:
    return (
        getattr(app, "_closing", False)
        or getattr(app, "_exit_prompt_open", False)
        or getattr(app, "_exit_waiting", False)
    )


def _check_model_language(app: Any, on_ready: Callable[[], None] | None = None) -> None:
    """Check a possible English-only mismatch before proceeding on Tk."""
    if _exit_in_progress(app) or getattr(app, "_live_en_only_asking", False):
        return
    ticket = app._live_language_check = object()
    language = _selected_language_code(app)
    # Automatic only risks English-only speech on a GPU. Most pairs never
    # need device detection, including the default English language.
    if _english_only_slug(app, language, "cuda") is None:
        if on_ready is not None:
            on_ready()
        return

    def config_values():
        return tuple(app.app_config.get(key) for key in (
            "live_model", "whisper_model", "device", "compute_type",
        ))

    selection = config_values()
    probe_config = {"device": selection[2], "compute_type": selection[3]}
    button = app.live_start_btn
    post_to_main = app.post_to_main
    audio_source = app.live_source_var.get() if on_ready is not None else None
    device_index = _selected_device_index(app) if on_ready is not None else None

    def current() -> bool:
        return (
            not _exit_in_progress(app)
            and app._live_language_check is ticket
            and app.live_start_btn is button
            and button.winfo_exists()
            and _selected_language_code(app) == language
            and config_values() == selection
            and (audio_source is None or (
                app.live_source_var.get() == audio_source
                and _selected_device_index(app) == device_index
                and not button.instate(["disabled"])
            ))
        )

    def apply(device: str) -> None:
        if not current():
            return
        pair = _english_only_pair(app, language, device)
        if pair is None or _confirm_model_language(
                app, language, pair, current, on_start=on_ready is not None):
            if on_ready is not None:
                on_ready()

    def worker() -> None:
        device = _live_device(probe_config)
        post_to_main(lambda: apply(device))

    try:
        threading.Thread(target=worker, name="live-device-check", daemon=True).start()
    except RuntimeError:
        logger.exception("Could not start the Live device check")
        # Automatic may still use the English-only main model on a GPU.
        apply("cuda")


def _confirm_model_language(
    app: Any, language: str | None, pair: tuple[str, str, str, str],
    current: Callable[[], bool], *, on_start: bool,
) -> bool:
    from app.dialogs import english_only_model as dlg

    slug, alt_value, alt_slug, device = pair
    prompt = _english_only_prompt(app, slug, alt_value, alt_slug, device)
    app._live_en_only_asking = True
    try:
        choice = dlg.ask_english_only(app, prompt)
        if not current():
            return False
        if choice == dlg.CHOICE_SWITCH:
            if not _switch_live_model(app, alt_value):
                return False
            app.log(f"Live: switched from '{slug}' (English only) to '{alt_slug}'.")
            if not on_start and alt_value == alt_slug and not _slug_downloaded(app, alt_slug):
                _download_live_model(app)
            return True
        if choice == dlg.CHOICE_KEEP:
            app._live_en_only_kept.add((slug, language or ""))
            return True
        if choice == dlg.CHOICE_CHOOSE:
            app.after(50, lambda: _open_model_menu(app) if current() else None)
        return False
    finally:
        app._live_en_only_asking = False


def _recovery_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="recording-recovery", daemon=True).start()


def _recording_label(item: recording_recovery.Recording) -> str:
    date = item.local_stamp("%Y-%m-%d %H:%M:%S") or "—"
    length = "—"
    if item.seconds is not None:
        minutes, tenths = divmod(round(item.seconds * 10), 600)
        hours, minutes = divmod(minutes, 60)
        length = f"{hours}:{minutes:02}:{tenths // 10:02}.{tenths % 10}"
    side = {"mic": _("Me"), "loopback": _("Computer")}.get(getattr(item, "source", ""), "")
    return (f"{side}  ·  " if side else "") + f"{date}  ·  {length}" + (
        "  ·  " + _("Transcript") if item.has_text else ""
    )


class _InterruptedRecordings:
    """Show available takes or a scan problem. Never start ASR on discovery."""

    def __init__(self, app: Any, parent: Any):
        self.app = app
        self.items: list[recording_recovery.Recording] = []
        self.busy = False
        self.frame = ttk.LabelFrame(parent, text=_("Interrupted recordings"))
        self.frame.columnconfigure(0, weight=1)
        self.picker = ttk.Combobox(self.frame, state="readonly", width=32)
        self.picker.bind("<<ComboboxSelected>>", lambda _event: self._buttons())
        self.open_btn = ttk.Button(self.frame, text=_("Open folder"), command=self._open)
        self.copy_btn = ttk.Button(self.frame, command=self._copy)
        self.warning = ttk.Label(self.frame)
        # The tab is built at app startup but may not be opened for hours.
        parent.bind("<Map>", self._refresh, add="+")

    def _background(self, work: Callable[[], Callable[[], None]], *, saving: bool = False) -> None:
        # A full shared callback queue must never strand these controls.
        # Poll only while work is pending. The worker never calls Tk.
        done: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self.busy = True
        self._buttons(saving=saving)

        def poll() -> None:
            if getattr(self.app, "_closing", False):
                return
            try:
                complete = done.get_nowait()
            except queue.Empty:
                self.app.after(100, poll)
                return
            self.busy = False
            self._buttons()
            complete()

        try:
            _recovery_thread(lambda: done.put(work()))
        except RuntimeError as error:
            self.busy = False
            self._buttons()
            logger.exception("Could not start recording recovery")
            self._show(self.items, str(error))
            return
        poll()

    def _refresh(self, _event: Any) -> None:
        if self.busy or _exit_in_progress(self.app):
            return
        from core import live

        mine = tuple(str(session.work_dir) for session, _mark in getattr(self.app, "_live_held", []))

        def scan() -> Callable[[], None]:
            errors: list[OSError] = []
            found: list[recording_recovery.Recording] = []
            legacy: list[str] = []
            try:
                found = recording_recovery.find_recordings(on_error=errors.append)
                legacy = live.find_leftover_sessions(exclude=mine)
            except Exception as error:
                logger.exception("Could not scan for interrupted recordings")
                errors.append(OSError(str(error)))

            def show_found() -> None:
                self._show(found, str(errors[0]) if errors else "")
                _report_leftover_sessions(self.app, legacy)

            return show_found

        self._background(scan)

    def _show(self, items: list[recording_recovery.Recording], error: str = "") -> None:
        previous = self._selected()
        self.items = items
        if not items and not error:
            self.frame.grid_remove()
            return
        self.frame.configure(text=_("Interrupted recordings"))
        if items:
            labels = [f"{i}/{len(items)}   {_recording_label(item)}"
                      for i, item in enumerate(items, 1)]
            self.picker.configure(values=labels)
            self.picker.current(items.index(previous) if previous is not None and previous in items else 0)
            self.open_btn.configure(text=_("Open folder"))
            self._buttons()
            self.picker.grid(row=0, column=0, sticky="ew", padx=6, pady=5)
            self.open_btn.grid(row=0, column=1, padx=4)
            self.copy_btn.grid(row=0, column=2, padx=6)
        else:
            for control in (self.picker, self.open_btn, self.copy_btn):
                control.grid_remove()
        if error:
            message = _("Could not check the files or folders.")
            self.warning.configure(text=message)
            self.warning.grid(row=1, column=0, columnspan=3, sticky="w", padx=6, pady=4)
            self.app.log(f"{message} {error}")
        else:
            self.warning.grid_remove()
        self.frame.grid(row=4, column=0, columnspan=3, sticky="ew", padx=8, pady=4)

    def _selected(self) -> recording_recovery.Recording | None:
        index = self.picker.current()
        return self.items[index] if 0 <= index < len(self.items) else None

    def _buttons(self, *, saving: bool = False) -> None:
        if not self.items:
            return
        item = self._selected()
        enabled = item is not None and not self.busy
        self.picker.configure(state="disabled" if self.busy else "readonly")
        self.open_btn.configure(state="normal" if enabled else "disabled")
        self.copy_btn.configure(
            text=_("Saving…") if saving else _("Save copy for transcription…"),
            state="normal" if enabled and item is not None and item.seconds is not None else "disabled",
        )

    def _open(self) -> None:
        item = self._selected()
        if item is not None and not self.busy:
            self._run(item, None)

    def _copy(self) -> None:
        item = self._selected()
        if self.busy or item is None or item.seconds is None:
            return
        try:
            destination = filedialog.askdirectory(
                parent=self.app, title=_("Save copy for transcription…"), mustexist=True,
            )
        except (OSError, tk.TclError) as error:
            show_error(self.app, _("Save copy for transcription…"),
                       _("Could not open the folder picker: {error}", error=str(error)))
            return
        if destination and not self.busy and not _exit_in_progress(self.app):
            self._run(item, Path(destination))

    def _run(self, item: recording_recovery.Recording, destination: Path | None,
             *, confirmed_watch: bool = False) -> None:
        watcher = getattr(self.app, "_folder_watcher", None)
        watched = watcher.folder if watcher is not None and watcher.is_running() else ""
        previous = self.app.fv.get() if destination is not None else None

        def confirm_watch() -> None:
            from tkinter import messagebox

            if _exit_in_progress(self.app):
                return
            if messagebox.askyesno(
                _("Watched folder"),
                _("Files saved here may be transcribed automatically. Save the copy?\n\n{folder}",
                  folder=str(destination)),
                default="no", parent=self.app,
            ) and not _exit_in_progress(self.app):
                self._run(item, destination, confirmed_watch=True)

        def complete(path: Path | None, error: str) -> None:
            if path is None:
                if destination is None:
                    show_error(self.app, _("Open folder failed"), _("Could not open that folder."), detail=error)
                else:
                    show_error(self.app, _("Could not save the file"),
                               _("Writing {file} failed.", file=str(destination)), detail=error)
            elif destination is None:
                self.app._open_folder(str(path))
            else:
                self.app.log(for_person(_("Saved {name}", name=str(path))))
                # A large copy may finish after the user picked other
                # media. A watched folder already queues its own files.
                if (not confirmed_watch and not _exit_in_progress(self.app)
                        and self.app.fv.get() == previous):
                    self.app._open_recent(str(path))

        def work() -> Callable[[], None]:
            try:
                if destination is not None and watched and not confirmed_watch:
                    from core.watcher import _is_inside

                    if _is_inside(watched, str(destination / "recording.wav")):
                        return confirm_watch
                result = item.checked_folder() if destination is None else item.save_copy(destination)
            except Exception as exc:
                return lambda reason=str(exc): complete(None, reason)
            return lambda: complete(result, "")

        self._background(work, saving=destination is not None)


#: The first device scan is still waiting for the system's sound service.
SOUND_NOT_READY = N_("The sound system of this computer is not ready yet. Please wait a moment.")
_WINDOWS_BLOCKED = N_("Windows is blocking the microphone — choose Open System Settings to allow access.")


def _mic_value(machine: bool, suffix: str) -> str | None:
    # By name: the type stubs declare winreg's API on Windows only.
    winreg: Any = importlib.import_module("winreg")

    root = winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    if suffix:
        path += "\\" + suffix
    try:
        with winreg.OpenKey(root, path) as key:
            value, kind = winreg.QueryValueEx(key, "Value")
            return value if kind == winreg.REG_SZ else None
    except OSError:
        return None


def _windows_mic_blocked() -> bool:
    """Read explicit refusals afresh, including after the first Windows prompt."""
    if sys.platform != "win32":
        return False
    if _mic_value(True, "") == "Deny" or _mic_value(False, "") == "Deny":
        return True
    try:
        scope = distribution._package_family_name() if distribution.is_store_build() else "NonPackaged"
    except (distribution.StoreBuildError, OSError, AttributeError):
        return False
    return _mic_value(False, scope) == "Deny"


def _open_microphone_settings(app: Any) -> None:
    # The OS handles permission changes. Only open its privacy page on click.
    try:
        launch = getattr(os, "startfile", None)
        if launch is not None:
            launch("ms-settings:privacy-microphone")
    except OSError as exc:
        show_error(app, _("Open failed"), _("Open System Settings"), detail=str(exc))


def build_live_tab(app: Any, parent: Any) -> None:
    """Construct the Live tab onto ``parent`` and wire it to ``app``."""
    app.live_session = None
    app.live_transcriber = None
    app._live_captions = None
    app._live_phones = None
    app._live_languages = []
    app.live_lines = []
    app._live_segments = []
    app._live_offset = 0.0
    app._live_dual_dirs = set()
    #: len(live_lines) at the last save; more lines = unsaved text.
    app._live_saved_count = 0
    #: Stopped sessions whose audio + text journal wait for the transcript to
    #: be saved: [(session, len(live_lines) when it ended)].
    app._live_held = []
    #: Files the transcript was saved to; session artifacts are never deleted if they are one.
    app._live_saved_paths = []
    app._live_poll_scheduled = False
    app._live_cancel_pending = False
    app._live_stop_reason = ""
    app._live_signal_hint = False
    app._live_language_check = None
    app._live_en_only_kept = set()

    app.live_source_var = tk.StringVar(value=_SOURCE_MIC)
    app._live_scanning = False
    app.live_device_var = tk.StringVar(value=translate(_DEFAULT_DEVICE))
    # English until another one is picked: naming the language is faster
    # and more reliable than auto-detect on short live chunks.
    app.live_lang_var = tk.StringVar(value="English")
    app.live_status_var = tk.StringVar(value=_("Idle."))
    _choices = _live_model_choices(app)
    from core.live_model import LIVE_DEFAULT

    _saved = str(app.app_config.get("live_model") or LIVE_DEFAULT).strip()
    labels_by_value = {value: label for label, value in _choices}
    if _saved not in labels_by_value:
        # A retired catalog entry must not survive behind the default label.
        _saved = LIVE_DEFAULT if LIVE_DEFAULT in labels_by_value else _choices[0][1]
        app.app_config["live_model"] = _saved
    app.live_model_var = tk.StringVar(value=labels_by_value[_saved])
    app.live_model_dl_var = tk.StringVar(value="")
    app._live_model_downloading = False

    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(3, weight=1)

    # ── Source ────────────────────────────────────────────────────────
    src = section_labelframe(
        parent, _("Audio source"),
        _("Choose what to listen to. 'Microphone' captures an input device; "
          "'System audio' captures whatever is currently playing on this "
          "computer — useful for a meeting, a video, or a call you are "
          "listening to."),
    )
    src.grid(row=0, column=0, sticky="ew", padx=15, pady=(15, 6))
    src.columnconfigure(0, weight=1)
    app.live_recovery = _InterruptedRecordings(app, src)

    # What to listen to and in which language: the two choices most sessions need. The rest
    # (device, model) waits under "More options".
    first = WrapRow(src)
    first.grid(row=0, column=0, columnspan=3, sticky="ew", padx=8, pady=(6, 4))
    source_cell = ttk.Frame(first)
    ttk.Label(source_cell, text=_("Source:")).pack(side="left")
    source_labels = {value: translate(value) for value in _SOURCE_MODES}
    app.live_source_combo = ttk.Combobox(
        source_cell, textvariable=translated_choice_var(src, app.live_source_var, source_labels),
        state="readonly", width=28,
    )
    # What the system can have at all; the first scan knows more.
    _refresh_sources(app, dict.fromkeys(("loopback", "dual"), os.name == "nt"))
    app.live_source_combo.pack(side="left", padx=(6, 0))
    app.live_source_combo.bind(
        "<<ComboboxSelected>>", lambda _e: _source_changed(app)
    )

    if sys.platform == "win32" or distribution.is_store_build():
        # The microphone's privacy page: shown with a microphone source (_sync_device_state).
        app.live_settings_btn = ttk.Button(
            source_cell, text=_("Open System Settings"), command=lambda: _open_microphone_settings(app),
        )
    first.add(source_cell)

    lang_cell = ttk.Frame(first)
    ttk.Label(lang_cell, text=_("Language:")).pack(side="left")
    # Same name->code table the Transcribe tab uses, so the two agree.
    # Entries with an empty code (yt-dlp's "Automatic") are dropped: they
    # mean auto-detect, which "Auto" above already covers, and listing
    # both makes the dropdown look like it offers two different things.
    from app.domain.languages import WHISPER_LANGUAGES, subtitle_language_label
    # live_lang_var keeps the English "Auto" or language name (see _selected_language_code);
    # only the shown labels are translated.
    lang_labels = {"Auto": pgettext("language choice", "Auto")}
    lang_labels.update((name, subtitle_language_label(name)) for name in WHISPER_LANGUAGES)
    saved_language = app.app_config.get("live_language")
    if isinstance(saved_language, str) and saved_language in lang_labels:
        app.live_lang_var.set(saved_language)
    app.live_lang_combo = ttk.Combobox(
        lang_cell, textvariable=translated_choice_var(src, app.live_lang_var, lang_labels),
        state="readonly", width=24,
        values=list(lang_labels.values()),
    )
    app.live_lang_combo.pack(side="left", padx=(6, 0))
    app.live_lang_combo.bind(
        "<<ComboboxSelected>>",
        lambda _e: _language_changed(app),
    )
    help_icon(
        lang_cell,
        _("Naming the language is more reliable than auto-detect for live "
          "audio: each chunk is short, and detection on a few seconds of "
          "speech can guess wrong and switch mid-session."),
    ).pack(side="left", padx=(6, 0))
    first.add(lang_cell)
    app.live_source_hint = wrap_to_width(
        ttk.Label(src, foreground=tokens.themed(tokens.TEXT_MUTED)))
    app.live_source_hint.grid(row=1, column=0, columnspan=3, sticky="ew", padx=8, pady=(0, 4))

    app.live_more_options = Disclosure(
        src, _("More options"), config=lambda: app.app_config,
        key="live_more_options_open", on_toggle=lambda: _save_config(app),
    )
    app.live_more_options.grid(row=2, column=0, columnspan=3, sticky="ew", padx=8, pady=(0, 6))
    more = ttk.Frame(app.live_more_options.body)
    more.pack(fill="x")
    more.columnconfigure(1, weight=1)
    ttk.Label(more, text=_("Device:")).grid(row=0, column=0, sticky="e", padx=(0, 8), pady=4)
    app.live_device_combo = ttk.Combobox(
        more, textvariable=app.live_device_var, state="readonly", width=48,
    )
    app.live_device_combo.grid(row=0, column=1, sticky="ew", pady=4)
    app.live_refresh_btn = ttk.Button(
        more, text=pgettext("button", "Refresh"), command=lambda: _rescan_devices(app),
    )
    app.live_refresh_btn.grid(row=0, column=2, sticky="w", padx=8, pady=4)

    # "n": the line under the picker (download progress) must not pull the label down.
    ttk.Label(more, text=_("Model:")).grid(
        row=1, column=0, sticky="ne", padx=(0, 8), pady=(scaled(more, 9), 4))
    _configure_model_styles(app, more)
    model_row = ttk.Frame(more)
    model_row.grid(row=1, column=1, sticky="ew", pady=4)
    model_row.columnconfigure(0, weight=1)
    app.live_model_btn = ttk.Menubutton(model_row, style=_MODEL_READY_STYLE)
    app.live_model_menu = tk.Menu(app.live_model_btn, tearoff=0)
    app.live_model_btn.configure(menu=app.live_model_menu)
    app.live_model_btn.grid(row=0, column=0, sticky="ew")
    app.live_model_dl_btn = ttk.Button(
        model_row, text=pgettext("button", "Download"), command=lambda: _download_live_model(app),
    )
    app.live_model_dl_btn.grid(row=0, column=1, sticky="w", padx=(8, 0))
    ttk.Label(model_row, textvariable=app.live_model_dl_var, foreground=tokens.themed(tokens.TEXT_MUTED)).grid(
        row=1, column=0, columnspan=2, sticky="w"
    )
    _rebuild_model_menu(app)
    _refresh_model_status(app)
    help_icon(
        more,
        _("Live text only keeps up if the model transcribes faster than you "
          "speak. Tiny (the default) keeps up on any computer; bigger models "
          "are more accurate but several times too slow on a computer without "
          "a supported graphics card. Models already on this computer are "
          "shown in bold; greyed ones still need a one-time download -- use "
          "the Download button next to the picker."),
    ).grid(row=1, column=2, sticky="nw", padx=8, pady=(scaled(more, 9), 4))

    app._live_drafts_running = False
    app._live_draft_probe = None
    app.live_drafts_var = tk.BooleanVar(value=app.app_config.get("live_drafts") is True)
    app.live_drafts_check = ttk.Checkbutton(
        more, text=_("Show words as I speak"), variable=app.live_drafts_var,
        command=lambda: _toggle_drafts(app), state="disabled",
    )
    app.live_drafts_check.grid(row=2, column=1, sticky="w", pady=4)
    if not distribution.is_store_build():
        app.live_obs_btn = ttk.Button(more, text=_("Send captions to OBS"), command=lambda: _open_obs(app))
        app.live_obs_btn.grid(row=5, column=1, sticky="w", pady=tokens.SPACE_XS)
    app.live_drafts_check.bind("<Map>", lambda _e: _check_drafts(app))
    app.live_draft_hint = wrap_to_width(ttk.Label(src, foreground=tokens.themed(tokens.TEXT_MUTED)))
    app.live_draft_hint.grid(row=3, column=0, columnspan=3, sticky="ew", padx=8, pady=(0, 4))
    app.live_draft_hint.grid_remove()

    if sys.platform == "win32":
        from app.widgets.dictation_controls import Controls
        app.dictation = Controls(app, src)
        app.dictation.frame.grid(row=4, column=0, columnspan=3, sticky="ew",
                                 padx=tokens.SPACE_SM, pady=(0, tokens.SPACE_XS))

    # ── Controls ──────────────────────────────────────────────────────
    ctl = ttk.Frame(parent)
    ctl.grid(row=1, column=0, sticky="ew", padx=15, pady=(0, 6))
    # One place for both: Start listening turns into Stop while a session runs (_set_running).
    slot = ttk.Frame(ctl)
    slot.pack(side="left")
    app.live_start_btn = ttk.Button(
        slot, text=_("Start listening"), style="Accent.TButton",
        command=lambda: None if _just_swapped(app) else _start(app),
    )
    app.live_start_btn.pack(ipady=4)
    app.live_stop_btn = ttk.Button(
        slot, text=pgettext("button", "Stop"), state="disabled",
        command=lambda: None if _just_swapped(app) else _stop(app),
    )
    app.live_keep_var = tk.BooleanVar(
        value=bool(app.app_config.get("live_keep_recording", False))
    )
    app.live_keep_check = ttk.Checkbutton(
        ctl, text=_("Keep the audio"), variable=app.live_keep_var,
        command=lambda: _on_keep_toggled(app),
    )
    app.live_keep_check.pack(side="left", padx=(16, 0))
    help_icon(
        ctl,
        _("When this is off, the last recording stays until you press Clear or Start, or close the app. "
          "It may stay longer to recover text or missing speech."),
    ).pack(side="left", padx=(4, 0))
    # Beside the button and wrapped: this line says when no sound arrives and what to check.
    app.live_status_text = wrap_to_width(ttk.Label(
        ctl, textvariable=app.live_status_var, foreground=tokens.themed(tokens.TEXT_MUTED),
    ))
    app.live_status_text.pack(side="left", fill="x", expand=True, padx=(16, 0))

    if not distribution.is_store_build():
        live_speakers.controls(app, more, ctl)

    # ── Level meter ───────────────────────────────────────────────────
    # iOS 9 Siri waves ported from SiriWave (MIT) plus a peak meter (see
    # app/widgets/audio_visualizer.py). Fed by the recorder's capture
    # thread via LiveSession.on_meter; drawing stays on Tk.
    from app.widgets.audio_visualizer import AudioVisualizer

    lvl = ttk.Frame(parent)
    lvl.grid(row=2, column=0, sticky="ew", padx=15, pady=(0, 6))
    lvl.columnconfigure(0, weight=1)
    # A slim strip: the room belongs to the text.
    app.live_visualizer = AudioVisualizer(lvl, height=scaled(lvl, 48))
    app.live_visualizer.frame.grid(row=0, column=0, sticky="ew")
    help_icon(
        lvl,
        _("Live audio level while listening. The waves move with the sound "
          "coming in; the bar underneath is a peak meter (green = normal "
          "speech, yellow = loud, red = close to clipping) with the level in "
          "dB at the top right. When nothing moves, nothing is being "
          "captured."),
    ).grid(row=0, column=1, padx=(8, 0))
    app.live_wait_label = ttk.Label(lvl, wraplength=scaled(lvl, 520))
    app.live_gap_label = ttk.Label(
        lvl, text=_("Some audio may be missing from this recording."),
        foreground=tokens.themed(tokens.WARNING_TEXT), wraplength=scaled(lvl, 520),
    )
    # A second warning line can squeeze the transcript out of a short
    # tab before the scroll page's next periodic measurement.
    refit = getattr(parent, "refit", None)
    if refit is not None:
        lvl.bind("<Configure>", lambda _event: refit(), add="+")

    # ── Transcript ────────────────────────────────────────────────────
    out = section_labelframe(
        parent, _("Live transcript"),
        _("Text appears a few seconds behind the speech: the app waits for a "
          "natural pause before transcribing, so words are not cut in half."),
    )
    out.grid(row=3, column=0, sticky="nsew", padx=15, pady=(0, 6))
    out.columnconfigure(0, weight=1)
    out.rowconfigure(0, weight=1)

    # A small requested height: the box grows with the window (row 3 has the weight), and a
    # tall request pushed the Save / Copy / Clear row below the fold at the default size.
    # On Linux Tk neither joins nor orders right-to-left letters; there a ReadingText does it.
    app.live_text = (ReadingText if rtl_shaping.applies() else tk.Text)(out, wrap="word", height=5)
    script_fonts.use_text_font(app.live_text)
    _make_readonly_but_selectable(app.live_text)
    app.live_text.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=8)
    bar = ttk.Scrollbar(out, orient="vertical", command=app.live_text.yview)
    bar.grid(row=0, column=1, sticky="ns", padx=(0, 8), pady=8)
    _keep_the_end(app.live_text, bar)
    # A non-selectable sibling, outside all transcript, export and sharing paths.
    app._live_draft = ""
    row = app.live_draft_row = ttk.Frame(out)
    row.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 4))
    row.columnconfigure(1, weight=1)
    ttk.Label(row, text=_("Draft")).grid(row=0, column=0, padx=(0, 8))
    app.live_draft_label = ttk.Label(row, width=1, foreground=tokens.themed(tokens.TEXT_MUTED))
    app.live_draft_label.grid(row=0, column=1, sticky="ew")
    row.grid_remove()

    actions = WrapRow(parent, gap=tokens.SPACE_SM)
    from app.dialogs.voice_note import VoiceMenu
    voice = VoiceMenu(more, app, lambda: _selected_language_code(app))
    voice.grid(row=4, column=1, sticky="w", pady=tokens.SPACE_XS)
    result = ttk.Frame(parent)
    result.grid(row=5, column=0)
    app.live_note_btn = ttk.Button(result, text=_("Create voice note"), command=voice.from_take)
    app.live_note_btn.grid(row=0, column=0, padx=tokens.SPACE_SM, pady=(0, tokens.SPACE_SM))
    app.live_note_btn.grid_remove()
    app.live_accurate_btn = ttk.Button(
        result, text=_("Save recording and transcribe again"),
        command=lambda: _accurate(app),
    )
    app.live_accurate_btn.grid(row=0, column=1, pady=(0, tokens.SPACE_SM))
    app.live_accurate_btn.grid_remove()
    actions.grid(row=4, column=0, sticky="ew", padx=15, pady=(0, 15))
    actions.add(ttk.Button(actions, text=_("Save transcript…"), command=lambda: _save(app)))
    actions.add(ttk.Button(actions, text=_("Copy all"), command=lambda: _copy(app)))
    app.live_mark_btn = ttk.Button(actions, text="★ " + _("Mark") + "  F7", state="disabled",
                                   command=lambda: _mark(app))
    actions.add(app.live_mark_btn)

    def shortcut(_event: Any) -> str | None:
        if parent.winfo_ismapped() and app.live_session is not None:
            _mark(app)
            return "break"
        return None

    parent.winfo_toplevel().bind("<F7>", shortcut, add="+")
    # A Text widget otherwise consumes the key before the toplevel binding.
    app.live_text.bind("<F7>", shortcut)
    actions.add(ttk.Button(actions, text=_("Caption window"), command=lambda: _open_captions(app)))
    if not distribution.is_store_build():
        phones = ttk.Frame(actions)
        app.live_phone_btn = ttk.Button(phones, text=_("Show on phones"), command=lambda: _open_phones(app))
        app.live_phone_btn.pack(side="left")
        app.live_end_share = ttk.Button(phones, text=_("Stop sharing"), command=lambda: _close_phones(app))
        actions.add(phones)
    actions.add(ttk.Button(actions, text=pgettext("button", "Clear"), command=lambda: _clear(app)))

    # The sound library asks the sound service of the system while it is imported, and that
    # service may not answer: nothing here may import it, or the window never opens.
    _apply_devices(app, [])
    _scan_devices(app, _first_scan)
    _sync_device_state(app)


def _keep_the_end(box: tk.Text, bar: ttk.Scrollbar) -> None:
    """A box at its end stays there when its size changes. A note above it takes the last rows out
    of sight, and :func:`_append_line` follows new lines only while the end is in sight."""
    at_end = False

    def scrolled(first: float, last: float) -> None:
        nonlocal at_end
        bar.set(first, last)
        at_end = float(last) >= 0.999

    def resized(_event: "tk.Event[Any]") -> None:
        if at_end:  # Tk says where the box stands only after this
            box.see("end")

    if isinstance(box, ReadingText):
        box.on_scroll = scrolled
    else:
        box.configure(yscrollcommand=scrolled)
    box.bind("<Configure>", resized, add="+")


# ------------------------------------------------------------- devices


def _first_scan() -> list[Any]:
    from core import live as _live

    return _live.list_input_devices()


def _apply_devices(app: Any, devices: list[Any]) -> None:
    from core.recorder import last_mic_scan

    app._live_mic_scan = last_mic_scan()
    previous = app.live_device_var.get()
    old = getattr(app, "live_device_keys", {})
    selected = old.get(previous)
    default = translate(_DEFAULT_DEVICE)
    labels = {f"{dev.index}: {dev.name}": dev for dev in devices}
    keys = {label: (dev.name, getattr(dev, "host_name", "")) for label, dev in labels.items()}
    # An index may now point at another microphone. When identical names
    # on the same host cannot be distinguished, require a fresh selection.
    choice = default if previous == default else ""
    if selected and list(old.values()).count(selected) == 1 and list(keys.values()).count(selected) == 1:
        choice = next(label for label, key in keys.items() if key == selected)
    app.live_device_keys = keys
    app.live_device_map = {label: dev.index for label, dev in labels.items()}
    app.live_device_combo.configure(values=[default, *labels])
    app.live_device_var.set(choice)


def _rescan_devices(app: Any) -> None:
    from core import recorder

    if (getattr(app, "_live_scanning", False) or app.live_start_btn.instate(["disabled"])
            or app.live_session is not None or getattr(app, "_live_startup", None) is not None
            or getattr(app, "vc_recorder", None) is not None):
        return
    app._live_language_check = None
    _scan_devices(app, recorder.rescan_mic_devices)


def _scan_devices(app: Any, scan: Callable[[], list[Any] | None]) -> None:
    """Run ``scan`` off the Tk thread, with Start off until it is back. The same thread asks which
    sources there are, because that imports the sound libraries too."""
    from core import live as _live

    app._live_scanning = True
    if getattr(app, "dictation", None):
        app.dictation.check.configure(state="disabled")
    button = app.live_refresh_btn
    button.configure(state="disabled")
    app.live_start_btn.configure(state="disabled")
    status = getattr(app, "live_status_var", None)
    waiting, before = translate(SOUND_NOT_READY), ""
    if status is not None:
        before = status.get()
        status.set(waiting)
    result: list[None | list[Any]] = []
    sources: dict[str, bool] = {}

    def worker() -> None:
        devices: list[Any] | None = []
        try:
            devices = scan()
        except Exception:
            logger.exception("Could not list the microphones")
        try:
            sources.update({mode: _live.is_available(mode) for mode in ("loopback", "dual")})
        except Exception:
            logger.exception("Could not check the audio sources")
        result.append(devices)

    def settle() -> None:
        if (app.live_refresh_btn is not button or getattr(app, "_closing", False)
                or not button.winfo_exists()):
            return
        if not result:
            app.after(_POLL_MS, settle)
            return
        app._live_scanning = False
        button.configure(state="normal")
        if getattr(app, "dictation", None):
            app.dictation.check.configure(state="normal")
        if not getattr(app, "_live_model_downloading", False):
            app.live_start_btn.configure(state="normal")
        if status is not None and status.get() == waiting:
            status.set(before)
        if result[0] is not None:
            _apply_devices(app, result[0])
        if sources and hasattr(app, "live_source_combo"):
            _refresh_sources(app, sources)
            _sync_device_state(app)

    try:
        threading.Thread(target=worker, name="live-scan", daemon=True).start()
    except RuntimeError:
        logger.exception("Could not launch microphone refresh")
        result.append(None)
    settle()


def _refresh_sources(app: Any, available: Mapping[str, bool]) -> None:
    """Offer the sources the last scan found. Rechecks Windows access after returning from the
    privacy settings."""
    sources = [_SOURCE_MIC]
    if available.get("loopback"):
        sources.append(_SOURCE_SYSTEM)
    if available.get("dual") and not _windows_mic_blocked():
        sources.append(_SOURCE_DUAL)
    app._live_dual_available = _SOURCE_DUAL in sources
    app._live_system_available = _SOURCE_SYSTEM in sources
    app.live_source_combo.configure(values=[translate(key) for key in sources])
    app.live_source_var.set(next(
        (s for s in sources if _SOURCE_MODES[s] == app.app_config.get("live_source")), _SOURCE_MIC,
    ))


def _save_config(app: Any) -> None:
    from core.config import save_config

    try:
        save_config(app.app_config)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save the Live tab preferences")


def _language_changed(app: Any) -> None:
    name = app.live_lang_var.get()
    if name != app.app_config.get("live_language"):
        app.app_config["live_language"] = name
        _save_config(app)
    _check_model_language(app)


def _source_changed(app: Any) -> None:
    from core.config import save_config

    _sync_device_state(app)
    mode = _SOURCE_MODES[app.live_source_var.get()]
    if mode != app.app_config.get("live_source"):
        app.app_config["live_source"] = mode
        try:
            save_config(app.app_config)
        except Exception:
            logger.exception("Could not save the Live audio source")


def _sync_device_state(app: Any) -> None:
    """The device picker only applies to microphone capture."""
    try:
        source = app.live_source_var.get()
        app.live_device_combo.configure(
            state=("disabled" if source == _SOURCE_SYSTEM else "readonly")
        )
        if not hasattr(app, "live_source_hint"):
            return
        dual = source == _SOURCE_DUAL
        app.live_keep_check.configure(state="disabled" if dual else "normal")
        if hasattr(app, "live_drafts_check") and app.live_more_options.is_open:
            _check_drafts(app)
        app.live_keep_var.set(dual or bool(app.app_config.get("live_keep_recording", False)))
        live_speakers.sync(app)
        if dual:
            hint = _("Both recordings are kept. Use headphones to reduce echo.")
        elif not app._live_system_available:
            hint = _("This computer cannot capture computer sound.")
        elif not app._live_dual_available:
            hint = _("This computer cannot capture microphone audio yet.")
        else:
            hint = ""
        app.live_source_hint.configure(text=hint)
        if hint:
            app.live_source_hint.grid()
        else:
            app.live_source_hint.grid_remove()
        settings = getattr(app, "live_settings_btn", None)
        if settings is not None:
            if source == _SOURCE_SYSTEM:
                settings.pack_forget()
            elif not settings.winfo_manager():
                settings.pack(**rtl_layout.pack_kw(settings, side="left", padx=(8, 0)))
    except Exception:  # noqa: BLE001
        logger.debug("Could not sync the device picker", exc_info=True)


def _selected_device_index(app: Any) -> int | None:
    label = app.live_device_var.get()
    return getattr(app, "live_device_map", {}).get(label)


def _selected_language_code(app: Any) -> str | None:
    """Display name -> language code, or None for auto-detect.

    Mirrors ``App._apply_transcribe_options``: an unknown name or an
    empty code means "let the model decide" rather than forcing a bad
    code onto the engine.
    """
    name = (app.live_lang_var.get() or "").strip()
    if not name or name.lower() == "auto":
        return None
    from app.domain.languages import WHISPER_LANGUAGES
    return WHISPER_LANGUAGES.get(name)


# ------------------------------------------------------------ start/stop


#: Start listening and Stop share one place: a double-click must not press both.
_SWAP_GUARD_S = 0.7


def _just_swapped(app: Any) -> bool:
    return time.monotonic() - float(getattr(app, "_live_swapped_at", 0.0) or 0.0) < _SWAP_GUARD_S


def _show_main_button(app: Any, running: bool) -> None:
    """Start listening while idle, Stop while a session runs, in the same place."""
    shown, hidden = app.live_start_btn, app.live_stop_btn
    if running:
        shown, hidden = hidden, shown
    if shown.winfo_manager():
        return
    had_focus = hidden.instate(["focus"])
    hidden.pack_forget()
    shown.pack(ipady=4)
    app._live_swapped_at = time.monotonic()
    if had_focus:
        shown.focus_set()


def _set_running(app: Any, running: bool) -> None:
    if getattr(app, "dictation", None):
        app.dictation.check.configure(state="disabled" if running else "normal")
    try:
        _show_main_button(app, running)
    except Exception:  # noqa: BLE001
        logger.debug("Could not swap the live buttons", exc_info=True)
    try:
        if hasattr(app, "live_drafts_check"):
            app._live_draft_probe = None
            app._live_drafts_running = running
            _draft_hint(app, "")
            if running:
                app.live_drafts_check.configure(state="disabled")
        app.live_start_btn.configure(state=("disabled" if running else "normal"))
        app.live_stop_btn.configure(state=("normal" if running else "disabled"))
        if getattr(app, "live_refresh_btn", None) is not None:
            app.live_refresh_btn.configure(state=("disabled" if running else "normal"))
        for widget in (app.live_source_combo, app.live_lang_combo):
            widget.configure(state=("disabled" if running else "readonly"))
        app.live_model_btn.configure(state=("disabled" if running else "normal"))
        app.live_model_dl_btn.configure(state=(
            "disabled" if running or getattr(app, "_live_model_downloading", False)
            else "normal"
        ))
        if not running:
            # A failed default probe can re-enumerate all devices on the
            # startup worker. Publish even after cancellation or failure.
            from core.recorder import last_mic_scan

            scan = last_mic_scan()
            if scan is not None and hasattr(app, "_live_mic_scan") and app._live_mic_scan is not scan:
                _apply_devices(app, scan)
            _sync_device_state(app)
        else:
            app.live_device_combo.configure(state="disabled")
    except Exception:  # noqa: BLE001
        logger.debug("Could not update live controls", exc_info=True)


#: config.json key: the macOS "will ask for the microphone" notice was shown once already.
_MAC_NOTICE_KEY = "mac_mic_notice_seen"


def _remember_mac_notice(app: Any) -> None:
    app.app_config[_MAC_NOTICE_KEY] = True
    from core.config import save_config

    try:
        save_config(app.app_config)
    except Exception:  # noqa: BLE001
        logger.exception("Could not save that the microphone notice was shown")


def _mac_mic_gate(app: Any, mode: str) -> bool:
    """macOS only: explain the microphone permission before listening. False = do not start.

    Before macOS asks (first use) the notice explains and listening goes on; when the microphone
    is denied or restricted, listening would only record silence, so the notice replaces the start.
    """
    if mode != "mic" or not mac_permissions.is_macos():
        return True
    status = mac_permissions.microphone_status()
    reason = mac_permissions.notice_reason(
        status, seen=bool(app.app_config.get(_MAC_NOTICE_KEY)))
    if reason is None:
        return True
    if reason == mac_permissions.REASON_FIRST_USE:
        _remember_mac_notice(app)
        show_mic_notice(app, reason)
        return True
    app.log(f"Live: microphone permission is {status}; not starting.")
    show_mic_notice(app, reason)
    return False


def _start(app: Any) -> None:
    from core import live as _live

    if (_exit_in_progress(app) or app.live_start_btn.instate(["disabled"])
            or getattr(app, "_live_scanning", False)):
        return
    source = app.live_source_var.get()
    mode = _SOURCE_MODES.get(source, "mic")
    if mode == "mic" and _windows_mic_blocked():
        message = translate(_WINDOWS_BLOCKED)
        app.live_status_var.set(message)
        show_error(app, _("Microphone access"), message)
        return
    if mode != "loopback" and hasattr(app, "live_device_keys") and not app.live_device_var.get():
        _reveal_options(app)
        app.live_device_combo.focus_set()
        app.live_device_combo.event_generate("<Down>")
        return
    if not _live.is_available(mode):
        from core.recorder import portaudio_install_command
        command = portaudio_install_command()
        show_error(
            app, _("Cannot listen yet"),
            _("This computer cannot capture that audio source yet.") + (f"\n\n{command}" if command else ""),
            detail="\n".join(filter(None, (_live.availability_reason(mode), command))),
        )
        return
    if not _mac_mic_gate(app, mode):
        return
    if app.live_source_var.get() == source:
        _check_model_language(app, lambda: _start_session(app, mode))


def _start_session(app: Any, mode: str) -> None:
    from core import live as _live
    from core.live_model import main_model_identity

    _expire_take(app)
    app._live_cues = {}
    if getattr(app, "_live_phones", None) is not None:
        if hasattr(app, "_live_session_start_line"):
            _close_phones(app)
        else:
            # A presenter may share before the first recording or after Clear.
            app._live_phones.resume()
    app._live_session_start_line = len(app.live_lines)
    app.live_status_var.set(_("Loading the speech model…"))
    if getattr(app, "live_gap_label", None) is not None:
        try:
            app.live_gap_label.grid_remove()
            if getattr(app, "_live_source_warning", ""):
                app.live_gap_label.configure(text=_("Some audio may be missing from this recording."))
                app._live_source_warning = ""
        except tk.TclError:
            logger.debug("Could not hide the Live recording warning", exc_info=True)
    app._live_cancel_pending = False
    app._live_stop_reason = ""
    app._live_signal_hint = False
    app._live_mac_notice_shown = False
    app._live_mac_authorized = False
    _set_running(app, True)
    worker_log = _live_log(app)

    language = _selected_language_code(app)
    drafts = (mode != "dual" and hasattr(app, "live_drafts_var") and app.live_drafts_var.get())
    model_snapshot = dict(app.app_config)
    device_index = _selected_device_index(app) if mode != "loopback" else None
    expected_mic = (getattr(app, "live_device_keys", {}).get(app.live_device_var.get())
                    if device_index is not None else None)
    work_dir = _live.session_work_dir()
    keep = mode == "dual" or _keep_recording(app)
    factory: Callable[..., Any] = _live.LiveSession
    if mode == "dual":
        from functools import partial
        from core.live_dual import DualSession

        factory = partial(DualSession, labels=(plain(_("Me")), plain(_("Computer"))))
        app._live_dual_dirs.add(work_dir)
    rules = corrections.parse(model_snapshot.get("corrections")).rules
    if rules:
        from functools import partial

        factory = partial(factory, correct_line=lambda text: corrections.correct_text(text, rules)[0])
    app._live_offset = max((seg["end"] for seg in getattr(app, "_live_segments", [])), default=0.0)
    viz = getattr(app, "live_visualizer", None)
    startup = app._live_startup = _LiveStartup()
    startup.recording_path = os.path.join(work_dir, "live-session.wav")

    def check_startup() -> None:
        # A full main-thread queue can drop the notification. Keep the
        # result on the startup and also check it from a Tk timer.
        if app._live_startup is not startup:
            return
        callback = startup.completion
        if callback is None:
            app.after(_POLL_MS, check_startup)
            return
        app._live_startup = None
        callback()

    def complete(callback: Callable[[], None]) -> None:
        startup.completion = callback
        app.post_to_main(check_startup)

    def cancelled() -> None:
        app._live_cancel_pending = False
        _stopped(app)

    def _meter(pcm: bytes, rate: int) -> None:
        # Runs on the recorder's capture thread: push_frames is
        # thread-safe (stores under a lock; drawing stays on Tk).
        try:
            if viz is not None and pcm:
                viz.push_frames(pcm, rate)
        except Exception:  # noqa: BLE001
            logger.debug("Live meter push failed", exc_info=True)

    @keep_awake()
    def worker() -> None:
        # Spawning a worker and loading a ~3 GB model takes tens of
        # seconds; doing it on the Tk thread would freeze the window.
        from app.services.live_service import LiveTranscriber

        transcriber = None
        session = None
        try:
            model_slug = _prepare_live_model(app, language)
            from core.live_model import live_model_config
            expected = live_model_config(model_snapshot, model_slug) if model_slug else model_snapshot
            if expected is None:
                raise RuntimeError("Live model unavailable. Check the download and press Start again.")
            expected_main = main_model_identity(expected)
            transcriber = LiveTranscriber(
                app.entry_file, language=language, log=worker_log,
                model_slug=model_slug, expected_main=expected_main,
            )
            # Serialize spawning with exit. Model loading stays outside the
            # lock so teardown can stop the worker even while it is loading.
            with startup.lock:
                if app._live_startup is not startup:
                    return
                startup.transcriber = transcriber
                transcriber.start(wait_ready=False)
            transcriber.wait_ready()
            decoder = transcriber
            session = factory(
                transcribe_chunk=lambda path: decoder.transcribe_chunk(path, defer_language=True),
                on_result=lambda result: decoder.accept_language(result),
                work_dir=work_dir,
                mode=mode,
                device_index=device_index,
                expected_mic=expected_mic,
                language=language,
                keep_recording=keep,
                on_meter=_meter,
                startup_cancel=startup.cancel,
            )
            with startup.lock:
                if app._live_startup is not startup:
                    return
                if app._live_cancel_pending:
                    # Stop was pressed during loading. No device has been
                    # opened, so only the model worker needs teardown.
                    transcriber.stop()
                    startup.transcriber = None
                    complete(cancelled)
                    return
            # A native device probe can stall. Exit must still be able to
            # claim and stop the speech worker while capture is being set up.
            running = getattr(transcriber, "is_running", None)
            if callable(running) and not running():
                raise RuntimeError("The live worker exited while loading the model.")
            session.start()
            if drafts:
                try:
                    from core.live_draft import start as start_drafts
                    # Preserve an explicit Base/Tiny path when Live overrides the main model.
                    draft_cfg = dict(model_snapshot, transcribe_backend=expected.get("transcribe_backend", "faster_whisper"))
                    start_drafts(session, draft_cfg, decoder.device, lambda: decoder.language, decoder.is_running)
                except Exception:
                    logger.debug("Live previews unavailable")
            with startup.lock:
                claimed_by_exit = app._live_startup is not startup
                if not claimed_by_exit:
                    startup.session = session
            if claimed_by_exit:
                try:
                    session.stop()
                except Exception:  # noqa: BLE001
                    logger.exception("Stopping live capture opened during exit failed")
                _finish_recording(session, keep)
                return
        except Exception as e:  # noqa: BLE001
            with startup.lock:
                closing = app._live_startup is not startup
                if not closing and transcriber is not None:
                    # Keep exit behind the teardown until the child is gone.
                    try:
                        transcriber.stop()
                    except Exception:  # noqa: BLE001
                        logger.exception("Stopping the failed live worker failed")
                startup.transcriber = None
                startup.session = None
            if closing and session is None:
                return
            logger.exception("Live session failed to start: %s", e)
            if session is not None:
                _finish_recording(session, False)  # the empty session folder
            if startup.cancel.is_set():
                if not closing:
                    complete(cancelled)
                return
            # Capture now, not `e` itself: Python deletes the `except ...
            # as e` name when this block exits (PEP 3110), which happens
            # before post_to_main's queued lambda ever runs on the Tk
            # thread -- a lambda closing over `e` directly raised
            # NameError there instead of calling _start_failed, leaving
            # the tab stuck showing "Loading the speech model..." with no
            # error and _set_running never reset to False (same bug class
            # fixed in app/widgets/voice_clone_tab.py, 2026-09-14).
            failure = e
            complete(lambda: _start_failed(app, failure, mode if session is not None else ""))
            return
        complete(lambda: _started(app, transcriber, session))

    app.post_to_main  # touch attr early so a missing bridge fails loudly
    try:
        threading.Thread(target=worker, name="live-start", daemon=True).start()
    except RuntimeError as error:
        app._live_startup = None
        _start_failed(app, error)
        return
    if hasattr(app, "after"):
        app.after(_POLL_MS, check_startup)


@dataclass
class _LiveStartup:
    """Own the live worker and capture until the window can take over."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    recording_path: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)
    transcriber: Any = None
    session: Any = None
    completion: Callable[[], None] | None = None


def _check_main_engine(app: Any, language: str | None) -> None:
    from core.live_model import require_local_engine

    cfg = app.app_config
    engine = str(cfg.get("transcribe_backend") or "faster_whisper").strip().lower()
    require_local_engine(engine)
    if engine == "nvidia_asr":
        from core.backends.nvidia_asr import recipe_for
        model = str(cfg.get("nvidia_asr_model_id") or "").strip()
        fixed = (recipe_for(model) or {}).get("writes")
        if fixed:
            notice = _("{name} writes {language} only, whatever language is picked.",
                       name=model, language=fixed)
            if language and language != fixed:
                raise RuntimeError(notice)
            if not language:
                app.post_to_main(lambda: app.log(for_person(notice)))


def _check_main_fallback(
    app: Any, language: str | None, slug: str, error: Exception | None = None
) -> None:
    """Refuse to fall back to an English-only main model for other speech.

    The fallback keeps listening possible when the live model is missing,
    but onto an English-only model it would bring back the silent wrong
    English text the English-only dialog exists to prevent. ``error`` is the
    download failure; without it the live model ``slug`` is not in the list.
    """
    from core.model_manager import DEFAULT_MODEL_SLUG, english_only_mismatch

    _check_main_engine(app, language)
    if app.app_config.get("transcribe_backend") in ("whisper_cpp", "nvidia_asr"):
        return
    main = str(app.app_config.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
    if not english_only_mismatch(app.app_config, main, language):
        return
    if error is not None:
        message = _(
            "Could not download the '{model}' model ({error}). The Transcribe tab's model "
            "({main_model}) understands English only, so it cannot stand in for it. Check the "
            "internet connection and press Start again, or pick another model in the Model list.",
            model=slug, error=error, main_model=main,
        )
    else:
        message = _(
            "The live model '{model}' is not in the model list. The Transcribe tab's model "
            "({main_model}) understands English only, so it cannot stand in for it. Check the "
            "internet connection and press Start again, or pick another model in the Model list.",
            model=slug, main_model=main,
        )
    raise RuntimeError(message)


def _prepare_live_model(app: Any, language: str | None) -> str | None:
    """Pick the live model and download it if needed (worker thread).

    Returns the catalog slug for the live worker, or None to load the
    main model. A failed download falls back to the main model rather
    than refusing to start, unless the main model understands English
    only and the language is not English (then this raises).
    """
    from core import live_model as _lm

    device = "cpu"
    if app.app_config.get("live_model") == _lm.LIVE_AUTO:
        device = _live_device(app.app_config)
    slug = _lm.resolve_live_slug(app.app_config, language, device)
    # Automatic may have probed a different device during the dialog.
    # Recheck the resolved choice and honor an explicit Keep for this pair.
    if _english_only_slug(app, language, device) is not None:
        raise RuntimeError("Live model settings changed. Check the model and press Start again.")
    if not slug:
        _check_main_engine(app, language)
        return None
    model_cfg = _lm.live_model_config(app.app_config, slug)
    if model_cfg is None:
        _check_main_fallback(app, language, slug)
        app.post_to_main(lambda: app.log(for_details(
            f"Live: unknown model '{slug}'; using the Transcribe tab's model."
        )))
        return None
    if not _lm.is_downloaded(model_cfg):
        startup = getattr(app, "_live_startup", None)

        def status(text: str) -> None:
            if (getattr(app, "_live_startup", None) is startup
                    and not getattr(app, "_live_cancel_pending", False)):
                app.live_status_var.set(text)

        app.post_to_main(lambda: status(
            _("Downloading the live model ({model}) — one time only…", model=slug)
        ))
        def progress(payload: dict[str, Any]) -> None:
            pct = payload.get("percent")
            if isinstance(pct, int) and pct:
                text = _("Downloading the live model ({model}) — {percent}%, one time only…",
                         model=slug, percent=pct)
                app.post_to_main(lambda: status(text))

        try:
            from core.model_manager import ensure_model

            ensure_model(model_cfg, progress_cb=progress)
        except Exception as e:  # noqa: BLE001
            logger.exception("Live model download failed")
            _check_main_fallback(app, language, slug, e)
            msg = f"Live: could not download '{slug}' ({e}); using the Transcribe tab's model."
            app.post_to_main(lambda: app.log(msg))
            return None
        def downloaded() -> None:
            if not getattr(app, "_closing", False):
                status(_("Loading the speech model…"))
                _rebuild_model_menu(app)
                _refresh_model_status(app)

        app.post_to_main(downloaded)
    app.post_to_main(lambda: app.log(f"Live: using the '{slug}' model."))
    return slug


def _started(app: Any, transcriber: Any, session: Any) -> None:
    if getattr(app, "_live_cancel_pending", False) or _exit_in_progress(app):
        # The user hit Stop while the model was still loading (see
        # _stop). Tear this session down immediately instead of
        # activating it — it must never become a running-but-unreachable
        # orphan.
        app._live_cancel_pending = False
        app.live_transcriber = transcriber
        app.live_session = session
        app.log("Live transcription started then immediately stopped (cancelled during load).")
        complete_stop = _stop_completion(app, session)

        def worker() -> None:
            try:
                session.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Stopping the just-started live session failed")
            try:
                transcriber.stop()
            except Exception:  # noqa: BLE001
                logger.exception("Stopping the live worker failed")
            complete_stop()

        _launch_stop(app, session, worker, "live-start-cancel")
        return

    app.live_transcriber = transcriber
    app.live_session = session
    app._live_listening_at = time.monotonic()
    if (panel := getattr(app, "_live_obs", None)) and panel.sender:
        panel.sender.arm(session.generation, 0.)
    if getattr(app, "live_mark_btn", None) is not None:
        app.live_mark_btn.configure(state="normal")
    app.live_status_var.set(_("Listening…"))
    app.log("Live transcription started.")
    try:
        viz = getattr(app, "live_visualizer", None)
        if viz is not None:
            viz.set_active(True)
    except Exception:  # noqa: BLE001
        logger.debug("Could not activate visualizer", exc_info=True)
    _schedule_poll(app)


def _start_failed(app: Any, error: Exception, mode: str = "") -> None:
    _stop_obs(app)
    app._live_cancel_pending = False
    if getattr(app, "_live_phones", None) is not None:
        app._live_phones.stopped()
    app.live_session = None
    app.live_transcriber = None
    _set_running(app, False)
    app.live_status_var.set(_("Idle."))
    try:
        viz = getattr(app, "live_visualizer", None)
        if viz is not None:
            viz.set_active(False)
    except Exception:  # noqa: BLE001
        logger.debug("Could not deactivate visualizer", exc_info=True)
    if mode == "mic" and _windows_mic_blocked():
        message = translate(_WINDOWS_BLOCKED)
        app.live_status_var.set(message)
        show_error(app, _("Microphone access"), message, detail=str(error))
        return
    if command := getattr(error, "install_command", ""):
        show_error(app, _("Cannot listen yet"),
                   _("To use the microphone, install this package and try again:") + f"\n\n{command}",
                   detail=f"{error}\n{command}")
        return
    _reveal_options(app)
    show_error(
        app, _("Could not start listening"),
        _("The live session could not be started. Under More options, press Refresh and pick "
          "another device, or choose another source, then try again."), detail=str(error),
    )


#: How long closing the app waits for a recording that is still being copied.
_COPY_AT_EXIT_S = 30.0
#: Presses of Stop this soon after the first one are ignored (double-click).
_STOP_DEBOUNCE_S = 2.0


def _open_obs(app: Any) -> None:
    from app.widgets.obs_window import ObsWindow
    if panel := getattr(app, "_live_obs", None):
        panel.window.deiconify()
        panel.window.lift()
    else:
        app._live_obs = ObsWindow(app)


def _stop_obs(app: Any) -> None:
    if panel := getattr(app, "_live_obs", None):
        try:
            panel.stop()
        except tk.TclError:
            logger.debug("OBS controls closed")


def _stop(app: Any) -> None:
    _stop_obs(app)
    app._live_language_check = None
    session = app.live_session
    transcriber = app.live_transcriber
    startup = getattr(app, "_live_startup", None)
    if startup is not None:
        startup.cancel.set()
    if session is None and startup is not None and startup.session is not None:
        # Capture is already running. Claim it now, even if the queued
        # notification is delayed or lost. Both later callbacks become stale.
        app._live_startup = None
        app._live_session_start_line = len(app.live_lines)
        session = app.live_session = startup.session
        transcriber = app.live_transcriber = startup.transcriber
    if session is None:
        # The worker is still loading the model and hasn't reached
        # _started yet. Recording the cancellation (instead of just
        # resetting the buttons and returning) is what closes the
        # unstoppable-session gap: _started checks this flag and tears
        # the just-created session down immediately, rather than the
        # request being silently dropped and the session running on
        # with Start re-enabled and no way left to stop it.
        app._live_cancel_pending = True
        app.live_status_var.set(_("Will stop once loading finishes…"))
        try:
            app.live_stop_btn.configure(state="disabled")
        except Exception:  # noqa: BLE001
            logger.debug("Could not update live controls", exc_info=True)
        return
    if getattr(app, "_live_draining", False):
        # A double-click on Stop must not land on "Discard rest" and drop the
        # last sentence: presses right after the first one are ignored.
        since = time.monotonic() - float(getattr(app, "_live_stop_at", 0.0) or 0.0)
        if since < _STOP_DEBOUNCE_S:
            logger.info("Live: Stop pressed again after %.2f s; ignored", since)
            return
        _discard_rest(app, session, transcriber)
        return
    # First press: the microphone stops now, but every chunk already
    # captured still gets transcribed -- a slow model used to lose its
    # whole backlog here to a fixed 10 s join timeout. The button turns
    # into "Discard rest" for anyone who does not want to wait.
    app._live_draining = True
    _show_draft(app, "")
    _show_waiting_audio(app, time.monotonic())
    if getattr(app, "live_mark_btn", None) is not None:
        app.live_mark_btn.configure(state="disabled")
    app._live_stop_at = time.monotonic()
    try:
        viz = getattr(app, "live_visualizer", None)
        if viz is not None:
            viz.set_active(False)
    except Exception:  # noqa: BLE001
        logger.debug("Could not deactivate visualizer", exc_info=True)
    try:
        app.live_stop_btn.configure(text=_("Discard rest"))
    except Exception:  # noqa: BLE001
        logger.debug("Could not update live controls", exc_info=True)
    app.live_status_var.set(_("Microphone off — transcribing what was already said…"))
    complete_stop = _stop_completion(app, session)

    def worker() -> None:
        try:
            session.stop_capture()
            session.wait_drained()
        except Exception as e:  # noqa: BLE001
            logger.exception("Stopping the live session failed: %s", e)
        try:
            if transcriber is not None:
                transcriber.stop()
        except Exception as e:  # noqa: BLE001
            logger.exception("Stopping the live worker failed: %s", e)
        complete_stop()

    _launch_stop(app, session, worker, "live-stop")


def _stop_completion(app: Any, session: Any) -> Callable[[], None]:
    """Apply the still-enabled Keep choice on Tk once the backlog is done."""
    done = threading.Event()

    def finish() -> None:
        if app.live_session is not session:
            return  # already completed, or exit claimed this session
        if not done.is_set():
            app.after(_POLL_MS, finish)
            return
        _stopped(app, _finish_take(app, session, _keep_recording(app)))

    def complete() -> None:
        done.set()
        app.post_to_main(finish)

    if hasattr(app, "after"):
        app.after(_POLL_MS, finish)  # also finish if the callback queue fills
    return complete


def _launch_stop(app: Any, session: Any, worker: Callable[[], None], name: str) -> None:
    try:
        threading.Thread(target=worker, name=name, daemon=True).start()
    except RuntimeError:
        # Even without another thread the recorder must receive Stop now.
        # Wait for the decoder by polling so a long backlog cannot freeze Tk.
        logger.exception("Could not start the live stop thread")
        session.stop_capture()

        def finish_when_drained() -> None:
            if app.live_session is not session:
                return
            if session.wait_drained(timeout=0):
                worker()  # stop_capture and wait_drained are idempotent
            else:
                app.after(_POLL_MS, finish_when_drained)

        finish_when_drained()


def _discard_rest(app: Any, session: Any, transcriber: Any) -> None:
    """Second Stop press while draining: drop the backlog and end now."""
    try:
        app.live_stop_btn.configure(state="disabled")
    except Exception:  # noqa: BLE001
        logger.debug("Could not update live controls", exc_info=True)
    app.live_status_var.set(_("Discarding the rest…"))

    def worker() -> None:
        try:
            dropped = session.discard_pending()
            note = (f"Live: discarded {dropped} untranscribed chunk(s) (Discard rest);"
                    " any chunk being transcribed was cancelled.")
            logger.warning(note)
            app.post_to_main(lambda: app.log(note))
        except Exception:  # noqa: BLE001
            logger.exception("Discarding live chunks failed")
        try:
            # Interrupts the chunk being transcribed right now; the drain
            # worker started by the first press then finishes promptly.
            if transcriber is not None:
                transcriber.stop()
        except Exception:  # noqa: BLE001
            logger.exception("Stopping the live worker failed")

    import threading

    threading.Thread(target=worker, name="live-discard", daemon=True).start()


def _finish_take(app: Any, session: Any, keep: bool) -> str:
    button = getattr(app, "live_accurate_btn", None)
    if button is not None:
        stamps = {}
        for name in ("recording_path", "computer_path"):
            try:
                path = getattr(session, name, "")
                info = os.stat(path, follow_symlinks=False)
                if info.st_size > 44:
                    stamps[path] = info
            except (OSError, TypeError):
                continue
        if stamps:
            session._take_stamps = stamps
            session.hold_for_transcription = not keep and session.mode != "dual"
            app._live_take = session
            app._live_mix = None
            app._live_preparing = None
            button.configure(state="normal")
            button.grid()
            if session.mode != "dual" and getattr(app, "live_note_btn", None) is not None:
                app.live_note_btn.grid()
    return _finish_recording(session, keep)


def _expire_take(app: Any) -> None:
    live_speakers.cancel(app)
    session = getattr(app, "_live_take", None)
    if session is None:
        return
    app._live_take = None
    app.live_accurate_btn.grid_remove()
    if getattr(app, "live_note_btn", None) is not None:
        app.live_note_btn.grid_remove()
    if session.hold_for_transcription:
        _protect_saved(app, session)
        session.expire_recording()


def _accurate(app: Any) -> None:
    """Save first, then use the ordinary model consent, destination and queue path."""
    from core.media_audio import repair_identity
    from core.task import TranscriptionTask

    session = getattr(app, "_live_take", None)
    if session is None or getattr(app, "_live_preparing", None) is session:
        return
    app._live_preparing = session
    app.live_accurate_btn.configure(state="disabled")
    session.keep_recording = True
    config = dict(app.app_config)
    existing = getattr(app, "_live_mix", None)
    mixed = existing is not None
    skipped_marks: list[float] = []
    completed: queue.SimpleQueue[list[TranscriptionTask]] = queue.SimpleQueue()
    consumed = False

    def collect() -> None:
        # The app's bounded callback queue can drop the worker notification.
        # Both paths run on Tk. Claim once before a modal preflight can re-enter.
        nonlocal consumed
        if consumed:
            return
        try:
            tasks = completed.get_nowait()
        except queue.Empty:
            app.after(_POLL_MS, collect)
            return
        consumed = True
        ready(tasks)

    def ready(tasks: list[TranscriptionTask]) -> None:
        if getattr(app, "_live_take", None) is session:
            app._live_preparing = None
            app.live_accurate_btn.configure(state="normal")
        if _exit_in_progress(app):
            return
        if not tasks:
            show_error(app, _("Could not save the file"), str(session.recording_path))
            return
        for moment in skipped_marks:
            app.log(f"Live: no unique recording for ★ at {moment:.2f} s")
        for task in tasks:
            app.log(for_person(_("Saved {name}", name=task.file_path)))
        if len(tasks) == 1:
            if mixed and getattr(app, "_live_take", None) is session:
                app._live_mix = (tasks[0].file_path, tasks[0].source_identity)
            app._check_task_destinations(tasks, lambda: app._enqueue_checked_file(tasks[0]))
        else:
            app._check_task_destinations(tasks, lambda: app._enqueue_checked_batch(tasks))

    def prepare() -> None:
        nonlocal mixed
        try:
            folder = _recording_folder(config)
            if session.hold_for_transcription:
                session.finish_recording()
            clocks: list[str] = []
            stamps: dict[str, os.stat_result] = {}
            if existing is not None:
                path, identity = existing
                if repair_identity(Path(path)) != identity:
                    raise OSError("The recording changed")
                paths = [path]
            else:
                try:
                    session.deliver_recording(folder)
                except OSError:
                    # A clock copy can fail after both WAVs were delivered.
                    if len(session.delivered_files(".wav")) != 2:
                        raise
                paths = session.delivered_files(".wav")
                stamps = session.delivery_stamps()
                if session.mode == "dual":
                    from core.live_mix import prepare as mix

                    try:
                        clocks = session.delivered_files(".clock")
                    except OSError:
                        clocks = []
                    if len(paths) == 2:
                        paths = mix(paths, session.labels, clocks=clocks, stamps=stamps, background=True)
                        mixed = len(paths) == 1
            tasks = [TranscriptionTask(path) for path in paths]
            marks = list(getattr(session, "marks", []))
            per_file = [marks] if len(paths) == 1 else [[], []]
            if marks and session.mode == "dual" and not mixed:
                from core.live_mix import separate_marks

                per_file, missing = separate_marks(paths, clocks, stamps, marks)
                skipped_marks.extend(missing)
            for task, times in zip(tasks, per_file):
                task.language = session.language
                task.live_marks = times
                task.source_identity = repair_identity(Path(task.file_path))
                stamp = stamps.get(task.file_path)
                if stamp and task.source_identity != (stamp.st_size, stamp.st_mtime_ns, stamp.st_ino):
                    raise OSError("The saved recording changed")
                if existing is not None and task.source_identity != existing[1]:
                    raise OSError("The mixed recording changed")
        except Exception:
            logger.exception("Could not prepare the live recording")
            tasks = []
        completed.put(tasks)
        app.post_to_main(collect)

    thread = threading.Thread(target=prepare, name="live-transcript", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        ready([])
        return
    app._live_deliveries = [t for t in getattr(app, "_live_deliveries", []) if t.is_alive()] + [thread]
    if hasattr(app, "after"):
        app.after(_POLL_MS, collect)


def _finish_recording(session: Any, keep: bool) -> str:
    """Delete the session's audio unless kept; returns the kept path."""
    try:
        session.keep_recording = keep or getattr(session, "mode", "") == "dual"
        if session.keep_recording and hasattr(session, "_delivery_requested"):
            session._delivery_requested = True
        return str(session.finish_recording() or "")
    except Exception:  # noqa: BLE001
        logger.exception("Cleaning up the live recording failed")
        return ""


def _report_leftover_sessions(app: Any, found: list[str] | None = None) -> None:
    """Older versions have no locks. Report locations without guessing ownership."""
    if found is None:
        from core import live

        mine = tuple(str(session.work_dir) for session, _mark in getattr(app, "_live_held", []))
        found = live.find_leftover_sessions(exclude=mine)
    label = _("Live transcript")
    for index, folder in enumerate(found[:20], 1):
        app.log(f"{label} · {index}/{len(found)} · {folder} (live-journal*.txt)")
    if len(found) > 20:
        app.log(f"{label} · +{len(found) - 20} · {Path(found[0]).parent}")


def _hold_session(app: Any, session: Any) -> None:
    """Remember a stopped session whose files wait for a saved transcript."""
    if getattr(session, "unsaved_text", False) is not True:
        return
    held = getattr(app, "_live_held", None)
    if held is None:
        held = app._live_held = []
    held.append((session, len(getattr(app, "live_lines", []) or [])))
    where = str(getattr(session, "work_dir", ""))
    if getattr(session, "cleared_unsaved_text", False):
        app.log(for_person(_("You can recover the cleared live text and session audio here.\n{folder}", folder=where)))
        return
    logger.info("Live session files kept until the transcript is saved: %s", where)
    app.log(f"Live: the session text and audio stay in {where} until the transcript is saved")
    _release_saved(app)


def _note_saved_path(app: Any, path: str) -> None:
    paths = getattr(app, "_live_saved_paths", None)
    if paths is None:
        paths = app._live_saved_paths = []
    paths.append(path)


def _protect_saved(app: Any, session: Any) -> None:
    """Tell the session which files hold the saved transcript."""
    protect = getattr(session, "protect_path", None)
    if not callable(protect):
        return
    for path in list(getattr(app, "_live_saved_paths", None) or []):
        protect(path)


def _release_one(app: Any, session: Any, *, discard: bool = False) -> bool:
    if getattr(session, "cleared_unsaved_text", False):
        return False
    if not discard and getattr(session, "unreported_text_events", 0):
        app.log(f"Live: text that could not reach the window remains in {session.work_dir} (live-journal*.txt and session audio)")
        return False
    _protect_saved(app, session)
    session.transcript_saved = True
    kept = _finish_recording(session, bool(getattr(session, "keep_recording", False)))
    if kept:
        _deliver_recording(app, session, kept)
    return True


def _output_folder(app: Any) -> str:
    return _recording_folder(app.app_config)


def _recording_folder(config: dict[str, Any]) -> str:
    """Where a recording goes: the folder downloads are saved to. Not a watched folder, which would
    transcribe (or upload) it by itself."""
    from app.dialogs.quick_start import default_output_folder
    from core.config import user_data_dir
    from core.watcher import _is_inside

    folder = default_output_folder(config)
    watched = str(config.get("watched_folder") or "").strip()
    if not os.path.isdir(folder) or (watched and _is_inside(watched, os.path.join(folder, "recording.wav"))):
        return str(user_data_dir() / "live-recordings")
    return folder


def _deliver_recording(app: Any, session: Any, kept: str, *, now: bool = False) -> None:
    """Copy the recording the person keeps out of the cache and say where it is. ``now``: at exit."""
    if (not now and getattr(session, "_delivery_pending", False) and session._deliver_lock.locked()
            and not getattr(session, "speaker_review", None)):
        return  # The active copy also handles transcript release.
    note = _incomplete_note(session)
    deliver = getattr(session, "deliver_recording", None)
    if not callable(deliver) or not getattr(session, "keep_recording", False):
        # Nobody asked for it: the audio stays with the session, because some words are missing.
        app.log(f"Live: the session audio was kept at {kept}{note}")
        return
    folder = _output_folder(app)
    review = getattr(session, "speaker_review", None) if not now else None
    if review:
        session.speaker_review = None  # Only the first delivery owns this review.

    def tell(paths: list[str]) -> None:
        if paths:  # two sources: their folder
            path = paths[0] if len(paths) == 1 else os.path.dirname(paths[0])
            app.log(for_person(_("Saved {name}", name=path),
                               detail=f"Live: the session audio was kept at {path}{note}"))

    def failed() -> None:
        """The recording still is where it was made, and is offered under Interrupted recordings."""
        app.log(for_person(display(_("Could not save the file") + f": {kept}"), problem=True,
                           detail=f"Live: could not copy the session audio to {folder}; "
                                  f"it was kept at {kept}{note}"))

    def work() -> None:
        try:
            paths = list(session.deliver_recording(folder, wait=not now))
        except Exception:  # noqa: BLE001 - whatever fails, the recording is not lost
            if review:
                review.done.set()
            logger.exception("Could not copy the live recording to %s", folder)
            if now:
                failed()
            else:
                app.post_to_main(failed)
            return
        if now and not paths:
            failed()  # the capture has not ended
        elif now:
            tell(paths)
        else:
            try:
                if paths:
                    app.post_to_main(lambda: tell(paths))
            finally:
                if review:
                    live_speakers.finish(review, session, paths)

    if now:
        work()
        return
    thread = threading.Thread(target=work, name="live-keep", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        if review:
            review.done.set()
        logger.exception("Could not start the thread that copies the live recording")
        if getattr(session, "_delivery_requested", False):
            session.delivery_failed()
        failed()
        return
    app._live_deliveries = [t for t in getattr(app, "_live_deliveries", None) or [] if t.is_alive()] + [thread]


def _release_saved(app: Any) -> None:
    """Delete the audio + journal of stopped sessions whose text is now saved."""
    held = getattr(app, "_live_held", None)
    if not held:
        return
    saved = int(getattr(app, "_live_saved_count", 0) or 0)
    still: list[tuple[Any, int]] = []
    for session, mark in held:
        if mark > saved or not _release_one(app, session):
            still.append((session, mark))
    app._live_held = still


def _release_all(app: Any, *, discard: bool = True) -> None:
    """Release held sessions, retaining unseen text unless explicitly discarded."""
    held = getattr(app, "_live_held", None) or []
    app._live_held = [
        (session, mark) for session, mark in held
        if not _release_one(app, session, discard=discard)
    ]


def _stopped(app: Any, kept: str = "") -> None:
    _stop_obs(app)
    session = app.live_session
    _show_draft(app, "")
    _show_capture_gap(app, session)
    # Drain whatever the tail produced before dropping the session.
    while _poll_once(app):
        pass
    phones = getattr(app, "_live_phones", None)
    if phones is not None:
        phones.stopped()
    if session is not None:
        if kept:
            live_speakers.begin(app, session)
        unsaved = getattr(session, "unsaved_text", False)
        _hold_session(app, session)
        if unsaved and not session.unsaved_text:
            kept = ""  # _release_saved already requested delivery.
    app.live_session = None
    app.live_transcriber = None
    app._live_draining = False
    _show_waiting_audio(app, time.monotonic())
    _log_pending_marks(app)
    if getattr(app, "live_mark_btn", None) is not None:
        app.live_mark_btn.configure(state="disabled")
    try:
        app.live_stop_btn.configure(text=pgettext("button", "Stop"))
    except Exception:  # noqa: BLE001
        logger.debug("Could not update live controls", exc_info=True)
    _set_running(app, False)
    reason = getattr(app, "_live_stop_reason", "")
    detail = getattr(session, "last_error", None)
    if (not reason and getattr(session, "mode", "") == "mic" and detail
            and not getattr(app, "_closing", False)):
        reason = _("Some audio may be missing from this recording.")
        show_error(app, _("Live transcription stopped"), reason, detail=detail)
    app.live_status_var.set(_("Stopped: {reason}", reason=reason) if reason else _("Stopped."))
    if (kept and session is not None and getattr(session, "unreported_text_events", 0)
            and hasattr(app, "live_speakers_var")
            and app.live_speakers_var.get() and session.mode == "mic"):
        app.live_status_var.set(_("Incomplete transcript."))
    app.log("Live transcription stopped.")
    if kept:
        _deliver_recording(app, session, kept)
    try:
        viz = getattr(app, "live_visualizer", None)
        if viz is not None:
            viz.set_active(False)
    except Exception:  # noqa: BLE001
        logger.debug("Could not deactivate visualizer", exc_info=True)


def _incomplete_note(session: Any) -> str:
    """Explain why the recording or transcript might be incomplete.

    A device or disk error may have interrupted both audio and text.
    """
    reason = getattr(session, "incomplete_reason", "")
    return f" ({reason})" if reason and isinstance(reason, str) else ""


def stop_live_session(app: Any) -> None:
    """Tear the session down on app exit. Safe when nothing is running."""
    _stop_obs(app)
    if getattr(app, "dictation", None):
        app.dictation.close()
    live_speakers.cancel(app)
    _close_phones(app)
    app._live_language_check = None
    captions = getattr(app, "_live_captions", None)
    if captions is not None:  # the main window is hidden already; stopping can take seconds
        try:
            captions.close()
        except tk.TclError:
            logger.debug("Could not close the caption window", exc_info=True)
    session = getattr(app, "live_session", None)
    transcriber = getattr(app, "live_transcriber", None)
    startup = getattr(app, "_live_startup", None)
    if startup is not None:
        startup.cancel.set()
        with startup.lock:
            app._live_startup = None
            transcriber = startup.transcriber
            session = app.live_session = startup.session
    settled = True  # no more text can still arrive for this session
    if session is not None:
        try:
            session.stop(timeout=3.0)
        except Exception:  # noqa: BLE001
            logger.exception("Live session teardown failed")
        # Checked BEFORE the last drain: once the transcribe thread has ended
        # nothing can be added after the drain below.
        idle = getattr(session, "is_idle", None)
        settled = bool(idle()) if callable(idle) else True
        # Text the tail produced during that wait belongs in the transcript.
        for _round in range(16):
            _poll_once(app)
            events = getattr(session, "events", None)
            if events is None or events.empty():
                break
        _log_pending_marks(app)
    if transcriber is not None:
        try:
            transcriber.stop()
        except Exception:  # noqa: BLE001
            logger.exception("Live worker teardown failed")
    # Save the words first: the recording is deleted unless kept, and it is the
    # only other copy of them. When the words cannot be saved (disk full, no
    # permission) the recording is kept instead of being deleted too.
    keep = _keep_recording(app)
    forced = False
    text_safe = True  # on disk, or the user chose not to save it
    discard = bool(getattr(app, "_live_exit_discard", False))
    declined = getattr(app, "_live_exit_prefix", None) if discard else None
    # Only an explicit whole-session discard includes undelivered events.
    # The exit question always names a visible prefix.
    discard_all = discard and declined is None
    first = 0
    if declined is not None:
        # The list is append-only until Clear replaces it. A modal dialog
        # can pump Tk and append new words even before the answer arrives.
        lines, count = declined
        if lines is app.live_lines:
            first = count
        discard = len(app.live_lines) == first
    if not discard:
        unsaved = has_unsaved_transcript(app)
        try:
            saved = (autosave_unsaved_transcript(app, first=first) if first
                     else autosave_unsaved_transcript(app))
        except Exception:  # noqa: BLE001 - whatever fails, the recording is still finished
            logger.exception("Autosaving the live transcript failed")
            saved = ""
        forced = bool(unsaved and not saved and not keep)
        keep = keep or forced
        text_safe = not (unsaved and not saved)
    _expire_take(app)
    if text_safe:
        _release_all(app, discard=discard_all)
    else:
        for held, _ in getattr(app, "_live_held", None) or []:
            logger.warning("Unsaved Live text and recording kept in %s", held.work_dir)
            try:
                held.leave_for_recovery()
                app.log(f"Live: could not save the transcript. Kept the recording in {held.work_dir}")
            except Exception:
                logger.exception("Could not release the Live recovery marker")
    if session is not None:
        _protect_saved(app, session)
        # Still transcribing (a backlog at exit): a later sentence is in the
        # journal but not in the file just saved, so nothing may be released.
        unseen = not discard_all and getattr(session, "unreported_text_events", 0)
        session.transcript_saved = (not getattr(session, "cleared_unsaved_text", False)
                                    and text_safe and settled and not unseen)
        if unseen:
            app.log(f"Live: text that could not reach the window remains in {session.work_dir} (live-journal*.txt and session audio)")
        if not settled:
            try:
                app.log(f"Live: the session was still transcribing at exit; its text and audio stay in {session.work_dir}")
            except Exception:  # noqa: BLE001
                logger.debug("Could not log the unfinished session", exc_info=True)
        kept = _finish_recording(session, keep)
        if kept:
            try:
                if forced:
                    app.log(f"The transcript could not be saved; the session audio was kept at {kept}")
                else:
                    _deliver_recording(app, session, kept, now=True)
            except Exception:  # noqa: BLE001 - the window may already be going away
                logger.debug("Could not log the kept recording", exc_info=True)
    for thread in getattr(app, "_live_deliveries", None) or []:
        thread.join(timeout=_COPY_AT_EXIT_S)  # the original stays in the cache if that is too short
    app.live_session = None
    app.live_transcriber = None
    try:
        viz = getattr(app, "live_visualizer", None)
        if viz is not None:
            viz.set_active(False)
    except Exception:  # noqa: BLE001
        logger.debug("Could not deactivate visualizer", exc_info=True)


# --------------------------------------------------------------- polling


def _schedule_poll(app: Any) -> None:
    if getattr(app, "_live_poll_scheduled", False):
        return
    app._live_poll_scheduled = True
    app.after(_POLL_MS, lambda: _poll(app))


def _poll(app: Any) -> None:
    app._live_poll_scheduled = False
    try:
        _poll_once(app)
        _check_health(app)
        _show_waiting_audio(app, time.monotonic())
    except Exception:  # noqa: BLE001
        logger.exception("Live poll failed")
    finally:
        # Always re-arm: one bad event must not stop the transcript from
        # updating for the rest of the session.
        if app.live_session is not None and not getattr(app, "_closing", False):
            _schedule_poll(app)


_NO_AUDIO_HINT = N_("Listening… no sound arrives from this device. "
                    "Check that it is connected and selected.")
_SILENT_HINT = N_("Listening… the device sends only silence. Check that it is "
                  "not muted and that this app may use the microphone.")
_QUIET_HINT = N_("Listening… the microphone is very quiet. Move closer or raise its "
                 "level in the sound settings.")
_SIGNAL_HINTS = {"no_audio": _NO_AUDIO_HINT, "silent": _SILENT_HINT, "quiet": _QUIET_HINT}
_NOTHING_PLAYS_HINT = N_("Listening… nothing is playing on this computer.")
#: Seconds without sound before the status line says so (as LiveSession.input_signal_state).
_QUIET_S = 5.0


def _nothing_plays(app: Any, session: Any) -> bool:
    """System audio is on, but the computer has been silent for some seconds. No fault (Windows
    sends no data while nothing plays), yet without a word the empty page looks broken."""
    if getattr(session, "mode", "") != "loopback":
        return False
    since = max(float(getattr(app, "_live_listening_at", 0.0) or 0.0),
                float(getattr(getattr(app, "live_visualizer", None), "last_sound_at", 0.0) or 0.0))
    return time.monotonic() - since >= _QUIET_S


def _missing_bridge(session: Any) -> str:
    """Without the plug-in to the sound server, Linux opens the sound card itself, which may be another
    input than the one chosen on the desktop. Looked up once per session: it reads all processes."""
    command = getattr(session, "sound_bridge", None)
    if not isinstance(command, str):
        from core.recorder import sound_bridge_command
        command = session.sound_bridge = sound_bridge_command()
    if not command:
        return ""
    return " " + _("To use the microphone, install this package and try again:") + " " + command


def _show_waiting_audio(app: Any, now: float) -> None:
    label = getattr(app, "live_wait_label", None)
    if label is None:
        return
    read = getattr(app.live_session, "waiting_seconds", None)
    if read is None or getattr(app, "_live_draining", False):
        app._live_wait_next = 0.
        try:
            if label.winfo_manager():
                label.grid_remove()
        except tk.TclError:
            # A closing tab must never interrupt Stop.
            logger.debug("Live wait label already gone", exc_info=True)
        return
    if now < getattr(app, "_live_wait_next", 0.):
        return
    app._live_wait_next = now + 1.
    seconds = read()
    if seconds < 1:
        label.grid_remove()
        return
    label.configure(text=_("{seconds} s of audio waiting", seconds=math.ceil(seconds)))
    if not label.winfo_manager():
        label.grid(**rtl_layout.grid_kw(label.master, row=2, column=0, sticky="w", padx=8))


def _show_capture_gap(app: Any, session: Any) -> None:
    # Status messages change on every chunk. Keep this visible through
    # Stop, outside the transcript and independent of the event queue.
    label = getattr(app, "live_gap_label", None)
    try:
        warning = getattr(session, "source_warning", "")
        fallback = getattr(session, "fallback_mic_name", None)
        if isinstance(fallback, str) and fallback:
            notice = _("Using system microphone: {name}", name=fallback)
            if not warning and getattr(session, "gap_detected", False):
                warning = _("Some audio may be missing from this recording.")
            warning = f"{warning}\n{notice}" if warning else notice
        if label is not None and (warning or getattr(session, "gap_detected", False)):
            if isinstance(warning, str) and warning != getattr(app, "_live_source_warning", ""):
                label.configure(text=warning or _("Some audio may be missing from this recording."))
                app._live_source_warning = warning
            if not label.winfo_manager():
                label.grid(**rtl_layout.grid_kw(label.master, row=1, column=0,
                                                sticky="w", padx=8, pady=(0, 6)))
        elif label is not None and session is not None and getattr(app, "_live_source_warning", ""):
            label.grid_remove()
            app._live_source_warning = ""
            label.configure(text=_("Some audio may be missing from this recording."))
    except tk.TclError:
        logger.debug("Could not display the Live recording warning", exc_info=True)


def _check_health(app: Any) -> None:
    """Notice a dead microphone or worker while the tab says Listening."""
    session = app.live_session
    _show_capture_gap(app, session)
    if session is None or getattr(app, "_live_draining", False):
        return
    if (getattr(session, "mode", "") == "mic" and mac_permissions.is_macos()
            and not getattr(app, "_live_mac_authorized", False)):
        status = mac_permissions.microphone_status()
        app._live_mac_authorized = status == mac_permissions.AUTHORIZED
        if status in (mac_permissions.DENIED, mac_permissions.RESTRICTED):
            _fail_live(app, _("Microphone access"), mac_blocked=True)
            return
    reason = ""
    try:
        reason = str(session.capture_error() or "")
    except Exception:  # noqa: BLE001
        logger.debug("Could not read the capture state", exc_info=True)
    if reason and getattr(session, "mode", None) == "mic" and _windows_mic_blocked():
        _fail_live(app, translate(_WINDOWS_BLOCKED), detail=reason)
        return
    if reason:
        _fail_live(app, _("Check that the audio device is connected and selected."), detail=reason)
        return
    transcriber = getattr(app, "live_transcriber", None)
    if transcriber is not None:
        try:
            if not transcriber.is_running():
                reason = _("The speech model process stopped unexpectedly.")
        except Exception:  # noqa: BLE001
            logger.debug("Could not read the worker state", exc_info=True)
    if reason:
        _fail_live(app, reason)
        return
    try:
        state = str(session.input_signal_state())
    except Exception:  # noqa: BLE001
        state = "ok"
    if state in _SIGNAL_HINTS:
        app._live_signal_hint = True
        hint = translate(_SIGNAL_HINTS[state])
        if state == "silent" and getattr(session, "mode", "") != "loopback":
            hint += _missing_bridge(session)
        app.live_status_var.set(hint)
        if (state == "silent" and mac_permissions.is_macos()
                and not getattr(app, "_live_mac_notice_shown", False)):
            # Once per session, and after the poll returns: a modal dialog inside the poll
            # would hold the transcript updates until it is closed.
            app._live_mac_notice_shown = True
            app.after(0, lambda: show_mic_notice(app, mac_permissions.REASON_BLOCKED))
    elif getattr(session, "computer_silent", False) is True:
        app._live_signal_hint = True
        app.live_status_var.set(f"{session.labels[1]}: " + _("No speech detected"))
    elif _nothing_plays(app, session):
        if not getattr(app, "_live_signal_hint", False):
            app._live_signal_hint = True
            app.live_status_var.set(translate(_NOTHING_PLAYS_HINT))
    elif getattr(app, "_live_signal_hint", False):
        app._live_signal_hint = False
        app.live_status_var.set(_("Listening…"))


def _fail_live(app: Any, reason: str, *, detail: str = "", mac_blocked: bool = False) -> None:
    """Stop a session that can no longer work and say why, once.

    Goes through the normal Stop path, so chunks already captured are
    still transcribed and nothing in the transcript is lost.
    """
    if (getattr(app, "_live_stop_reason", "") or app.live_session is None
            or getattr(app, "_closing", False)):
        return  # already handled, or the app is exiting (teardown stops it)
    app._live_stop_reason = reason
    interrupted = getattr(app.live_session, "mark_interrupted", None)
    if callable(interrupted):
        interrupted()
    app.log(for_details(f"Live error: {detail or reason}"))
    if getattr(app, "_live_draining", False):
        return  # already stopping; _stopped shows the reason
    _stop(app)
    app.live_status_var.set(_("Stopped listening: {reason}", reason=reason))
    # After the poll returns: a modal dialog inside the poll would hold
    # the transcript updates until it is closed.
    if mac_blocked:
        if not getattr(app, "_live_mac_notice_shown", False):
            app._live_mac_notice_shown = True
            app.after(0, lambda: show_mic_notice(app, mac_permissions.REASON_BLOCKED))
        return
    app.after(0, lambda: show_error(
        app, _("Live transcription stopped"),
        reason if detail else _("Listening stopped because of a problem with the audio source or "
          "the speech model. The text so far is kept."),
        detail=detail or reason,
    ))


def _mark(app: Any) -> None:
    session = app.live_session
    if session is not None and not getattr(app, "_live_draining", False):
        session.mark()


def _log_pending_marks(app: Any) -> None:
    for moment in getattr(app, "_live_pending_marks", []):
        app.log(f"Live could not match the ★ at {moment:.2f} s to a line.")
    app._live_pending_marks = []


def _place_mark(app: Any, moment: float) -> None:
    start = getattr(app, "_live_session_start_line", 0)
    at = app._live_offset + moment
    lookup = getattr(app.live_session, "cue_for_mark", None)
    cue = lookup(moment) if lookup else 0
    target = getattr(app, "_live_cues", {}).get(cue)
    for i in range(start, len(app._live_segments)):
        row = app._live_segments[i]
        if (i == target if cue else row["start"] <= at < row["end"]):
            row["marked"] = True
            app._live_saved_count = min(getattr(app, "_live_saved_count", 0), i)
            break
    else:
        if not hasattr(app, "_live_pending_marks"):
            app._live_pending_marks = []
        app._live_pending_marks.append(moment)

    # Display decoration only. The original words go to Copy, phones and writers.
    widget = getattr(app, "live_text", None)
    if widget is not None:
        bottom = widget.yview()[1] >= .999
        minutes, seconds = divmod(int(moment), 60)
        line = f"★ {minutes:02}:{seconds:02}\n"
        if not hasattr(app, "_live_decorations"):
            app._live_decorations = {}
        app._live_decorations.setdefault(len(getattr(app, "live_lines", [])), []).append(line)
        widget.tag_configure("live_mark", foreground=tokens.themed(tokens.TEXT_MUTED))
        if isinstance(widget, ReadingText):
            widget.add_text(line, line, "live_mark")
        else:
            widget.insert("end", line, "live_mark")
        if bottom:
            widget.see("end")


def _show_draft(app: Any, text: str) -> None:
    if text == getattr(app, "_live_draft", ""):
        return
    app._live_draft = text
    _refresh_captions(app)
    try:
        if not text:
            app.live_draft_row.grid_remove()
        rtl = is_rtl_text(text)
        app.live_draft_label.configure(text=display_line(text, rtl), anchor="e" if rtl else "w")
        if text:
            app.live_draft_row.grid()
    except Exception:  # a broken preview widget must never cost a final
        logger.debug("Could not refresh preview")


def _poll_once(app: Any) -> int:
    session = app.live_session
    if session is None:
        return 0
    try:
        events = session.drain_events()
    except Exception:  # noqa: BLE001
        logger.exception("Draining live events failed")
        return 0
    for ev in events:
        try:
            if ev.kind == "draft":
                if not getattr(app, "_live_draining", False):
                    _show_draft(app, ev.text)
            elif ev.kind == "text":
                _show_draft(app, "")
                cue = getattr(ev, "journal_line", 0)
                _append_line(app, ev.text, getattr(ev, "language", "") or getattr(session, "language", ""))
                segments = getattr(app, "_live_segments", None)
                if ev.text and segments is not None:
                    offset = app._live_offset
                    segments.append({
                        "speaker": getattr(ev, "speaker", ""),
                        "text": replace_lone_surrogates(getattr(ev, "raw_text", "") or ev.text),
                        "start": offset + ev.start, "end": offset + ev.end,
                    })
                    if cue:
                        if not hasattr(app, "_live_cues"):
                            app._live_cues = {}
                        app._live_cues[cue] = len(segments) - 1
                    pending = getattr(app, "_live_pending_marks", [])
                    if pending:
                        left = [t for t in pending if not ev.start <= t < ev.end
                                or (cue and session.cue_for_mark(t) != cue)]
                        if len(left) != len(pending):
                            segments[-1]["marked"] = True
                            app._live_pending_marks = left
                acknowledge = getattr(session, "text_reported", None)
                if callable(acknowledge):
                    acknowledge()
                if (panel := getattr(app, "_live_obs", None)) and panel.sender:
                    try:
                        panel.sender.offer(ev, session.elapsed())
                    except Exception:
                        panel.sender.missed = True
            elif ev.kind == "mark":
                _place_mark(app, ev.start)
            elif ev.kind == "warning":
                app.live_status_var.set(ev.detail)
                app.log(f"Live: {ev.detail}")
            elif ev.kind == "error":
                # stop_capture repeats the recorder error shown by _fail_live.
                # Keep unrelated failures visible even while draining the tail.
                if not (getattr(app, "_live_stop_reason", "") and ev.detail == getattr(session, "last_error", None)):
                    app.log(f"Live error: {ev.detail}")
            elif ev.kind == "fatal":
                _fail_live(app, _("Transcription keeps failing: {error}", error=ev.detail))
            elif ev.kind == "state" and ev.detail == "started":
                app.live_status_var.set(_("Listening…"))
        except Exception:  # noqa: BLE001 - one status callback must not lose later text
            logger.exception("Could not dispatch live event %s", ev.kind)
    if getattr(app, "_live_draining", False):
        try:
            left = int(session.pending_chunks())
        except Exception:  # noqa: BLE001
            left = 0
        if left > 0:
            app.live_status_var.set(ngettext(
                "Microphone off — transcribing {n} remaining part… (Discard rest to skip)",
                "Microphone off — transcribing {n} remaining parts… (Discard rest to skip)",
                left,
            ))
    if hasattr(app, "live_draft_hint"):
        _draft_hint(app, "" if getattr(app, "_live_draining", False) else getattr(session, "draft_status", ""))
    return len(events)


def _publish_phone(app: Any, text: str, language: str) -> None:
    try:
        app._live_phones.publish(text, language or "und")
    except Exception:
        logger.warning("Could not publish a caption")


def _append_line(app: Any, text: str, language: str = "") -> None:
    if not text:
        return
    # A lone surrogate half cannot be written as UTF-8 (the saves and the exit
    # autosave) and Tk may refuse it too: replace it where the text enters.
    text = replace_lone_surrogates(text)
    app.live_lines.append(text)
    if hasattr(app, "_live_languages"):
        app._live_languages.append(language or "und")
    # Finals follow the screen. Journal retries must never resend a caption.
    if getattr(app, "_live_phones", None) is not None:
        _publish_phone(app, text, language)
    try:
        widget = app.live_text
        at_bottom = widget.yview()[1] >= 0.999
        start = widget.index("end-1c")
        # Widget stays state="normal" (see _make_readonly_but_selectable);
        # only the <Key> filter keeps the user from typing into it, so
        # this insert needs no enable/disable dance around it.
        if isinstance(widget, ReadingText):
            widget.add_text(text + "\n", text + "\n", rtl=begins_rtl(text))
        else:
            widget.insert("end", text + "\n")
        script_fonts.tag_script_lines(widget, start, "end",
                                      language=_selected_language_code(app))
        # Only follow the tail when the user has not scrolled up to read
        # something earlier — yanking the view is worse than lagging it.
        if at_bottom:
            widget.see("end")
    except Exception:  # noqa: BLE001
        logger.debug("Could not append live text", exc_info=True)
    _refresh_captions(app)


def _redraw_review(app: Any) -> None:
    """Replace displayed lines without sending the finals to listeners again."""
    widget = app.live_text
    position = widget.yview()[0]
    if isinstance(widget, ReadingText):
        widget.clear_text()
    else:
        widget.delete("1.0", "end")
    marks = getattr(app, "_live_decorations", {})
    for i in range(len(app.live_lines)+1):
        for mark in marks.get(i, ()):
            if isinstance(widget, ReadingText):
                widget.add_text(mark, mark, "live_mark")
            else:
                widget.insert("end", mark, "live_mark")
        if i < len(app.live_lines):
            text = app.live_lines[i] + "\n"
            if isinstance(widget, ReadingText):
                widget.add_text(text, text, rtl=begins_rtl(app._live_segments[i]["text"]))
            else:
                widget.insert("end", text)
    script_fonts.tag_script_lines(widget, "1.0", "end", language=_selected_language_code(app))
    widget.yview_moveto(position)


# -------------------------------------------------------- caption window


def _close_phones(app: Any) -> None:
    phones = getattr(app, "_live_phones", None)
    if phones is not None:
        phones.close()


def _open_phones(app: Any) -> None:
    if distribution.is_store_build():
        return
    from app.widgets.live_share_window import PhoneWindow

    if app._live_phones is not None:
        app._live_phones.window.deiconify()
        app._live_phones.window.lift()
        return
    phones = app._live_phones = PhoneWindow(app)
    if hasattr(app, "live_end_share"):
        app.live_end_share.pack(side="left", padx=(tokens.SPACE_SM, 0))
    start = getattr(app, "_live_session_start_line", 0)
    for text, language in zip(app.live_lines[start:], app._live_languages[start:]):
        phones.publish(text, language)
    if app.live_session is None and getattr(app, "_live_startup", None) is None:
        phones.stopped()


def _open_captions(app: Any) -> None:
    captions = getattr(app, "_live_captions", None)
    if captions is not None:
        captions.bring_forward()
        return
    # The status line says more than the hint while a session starts, runs or has failed.
    trace = app.live_status_var.trace_add("write", lambda *_args: _refresh_captions(app))

    def hint() -> str:
        idle = getattr(app, "live_session", None) is None and str(app.live_start_btn.cget("state")) == "normal"
        return _("Start listening") if idle else app.live_status_var.get()

    def closed() -> None:
        app._live_captions = None
        app.live_status_var.trace_remove("write", trace)
        from core.config import save_config

        try:
            save_config(app.app_config)
        except Exception:  # noqa: BLE001
            logger.exception("Could not save the caption window's place")

    app._live_captions = CaptionWindow(
        app.live_text.winfo_toplevel(), app.app_config, read_lines=lambda: app.live_lines, read_hint=hint,
        read_language=lambda: _selected_language_code(app), on_close=closed,
        read_draft=lambda: getattr(app, "_live_draft", ""),
    )
    if sys.platform == "darwin" and not getattr(app, "_caption_mouse_bound", False):
        # Aqua sometimes routes the end of a quick drag to the main window.
        # Bind once for the lifetime of that window, never retain a closed caption.
        def finish_drag(event: tk.Event[Any]) -> None:
            if (current := app._live_captions) is not None and current._drag is not None:
                current._release(event)
                current._give_back()

        def main_press(_event: tk.Event[Any]) -> None:
            if (current := app._live_captions) is not None and current._drag is None:
                current.escape_pending = False

        root = app.live_text.winfo_toplevel()
        root.bind("<ButtonRelease-1>", finish_drag, add="+")
        root.bind("<ButtonPress-1>", main_press, add="+")
        app._caption_mouse_bound = True


def _refresh_captions(app: Any) -> None:
    captions = getattr(app, "_live_captions", None)
    if captions is None:
        return
    try:
        captions.refresh()
    except tk.TclError:
        logger.debug("Could not refresh the caption window", exc_info=True)


# --------------------------------------------------------------- actions


def _transcript_text(app: Any, *, first: int = 0) -> str:
    # Also replaced here: the lines are plain list entries anything can fill.
    lines = getattr(app, "live_lines", []) or []
    return replace_lone_surrogates("\n".join(lines[first:] if first else lines)).strip()


def has_unsaved_transcript(app: Any) -> bool:
    """True when the Live tab holds text added since the last save."""
    lines = getattr(app, "live_lines", None) or []
    return bool(_transcript_text(app)) and len(lines) > int(
        getattr(app, "_live_saved_count", 0) or 0
    )


def _save_revision(path: str) -> tuple[int, int, viewer_exports.FileStamp] | None:
    """Identify the selected destination, including edits that preserve timestamps."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    stamp = viewer_exports.file_stamp(path) if stat.S_ISREG(before.st_mode) else None
    after = os.lstat(path)
    same = os.path.samestat(before, after)
    if not same:
        from core.paths import keeps_file_identity

        # Some shares give a file another ID once it was opened. Its size, time and content decide there.
        same = (stat.S_ISREG(after.st_mode) and not keeps_file_identity(path)
                and (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns))
    if stamp is None or not same:
        raise OSError(_("The selected file changed. Choose it again."))
    return after.st_dev, after.st_ino, stamp


def _save_text_atomically(
    path: str, text: str | bytes, *, autosave: bool = False,
    previous: tuple[int, int, viewer_exports.FileStamp] | None = None,
) -> str:
    """Publish synced text. Only a manual Save may replace the chosen name."""
    staged = os.path.join(
        os.path.dirname(os.path.abspath(path)), f".live-{uuid.uuid4().hex}.part",
    )
    created = False
    try:
        from core._checkpoint import _strict_sync

        if isinstance(text, bytes):
            with open(staged, "xb") as binary:
                created = True
                binary.write(text)
                _strict_sync(binary)
        else:
            with open(staged, "x", encoding="utf-8", errors="replace") as fp:
                created = True
                fp.write(text)
                _strict_sync(fp)
        if autosave or previous is None:
            from core.paths import publish_new_file

            # Keep incomplete writes private. A competing window can win
            # any public name, even after we have finished writing.
            stem, extension = os.path.splitext(path)
            for number in range(1, 100):
                suffix = f"-{number}" if number > 1 else ""
                path = stem + suffix + extension
                try:
                    publish_new_file(Path(staged), Path(path))
                    created = False
                except FileExistsError:
                    if not autosave:
                        raise
                    continue
                break
            else:
                raise FileExistsError("No free Live transcript file name")
        else:
            # Only the file selected in the dialog may be overwritten.
            with viewer_exports.transcript_locks(path):
                if _save_revision(path) != previous:
                    raise FileExistsError(_("The selected file changed. Choose it again."))
                replace_with_retry(Path(staged), Path(path), attempts=10, delay=0.1)
                created = False
        # Releasing the held sessions removes the journal and often the
        # WAV. Persist the final name as well as the staged bytes first.
        recording_recovery.sync_directory(Path(path).parent)
        # Check the published copy, including same-size substitutions. Text
        # streams convert newlines on Windows, rendered documents are binary.
        expected = text if isinstance(text, bytes) else text.replace("\n", os.linesep).encode("utf-8", "replace")
        revision = _save_revision(path)
        if revision is None or revision[2] != viewer_exports.stamp_for_bytes(os.lstat(path), expected):
            raise OSError("The saved Live transcript could not be verified")
        return path
    finally:
        if created:
            try:
                os.unlink(staged)
            except OSError:
                logger.warning("Could not remove live transcript staging file %s", staged)


def _session_aliases(app: Any, path: str) -> list[tuple[Any, str]]:
    """Remember session files aliased by the target before replacement breaks the link."""
    sessions = [getattr(app, "live_session", None)]
    sessions.extend(session for session, _mark in getattr(app, "_live_held", []) or [])
    aliases = []
    for session in sessions:
        if not callable(getattr(session, "protect_path", None)):
            continue
        for artifact in (
            getattr(session, "journal_path", ""), getattr(session, "recording_path", ""),
        ):
            if not artifact:
                continue
            try:
                if os.path.samefile(path, artifact):
                    aliases.append((session, artifact))
            except OSError:
                pass
    return aliases


def _reserve_save_target(app: Any, path: str) -> list[tuple[Any, str]]:
    """Keep cleanup from deleting this Save's target while it is being written."""
    sessions = [getattr(app, "live_session", None)]
    sessions.extend(session for session, _mark in getattr(app, "_live_held", []) or [])
    reservations = []
    for session in sessions:
        protect = getattr(session, "protect_path", None)
        undo = getattr(session, "unprotect_path", None)
        if not callable(protect) or not callable(undo):
            continue
        if protect(path) is True:
            reservations.append((session, path))
        # Replacing a hard link breaks its relationship with the original.
        # Reserve matching session artifacts before that relationship is lost.
        for artifact in (
            getattr(session, "journal_path", ""), getattr(session, "recording_path", ""),
        ):
            if not artifact:
                continue
            try:
                if os.path.samefile(path, artifact) and protect(artifact) is True:
                    reservations.append((session, artifact))
            except OSError:
                pass
    return reservations


def _check_dual_target(app: Any, owners: list[Any], path: str) -> None:
    """Protect both native tracks and their clocks, even after a previous Save."""
    folders = set(getattr(app, "_live_dual_dirs", ()))
    folders.update(s.work_dir for s in owners if getattr(s, "mode", "") == "dual")
    target = Path(path)
    for folder in folders:
        for name in (recording_recovery.LIVE_AUDIO, recording_recovery.COMPUTER_AUDIO,
                     recording_recovery.MARKER, "live-mic.clock", "live-loopback.clock"):
            artifact = Path(folder) / name
            try:
                if target.resolve() == artifact.resolve() or target.samefile(artifact):
                    raise OSError("Choose a different filename. This file belongs to a live recording.")
            except FileNotFoundError:
                continue


def _save(app: Any) -> bool:
    """Ask for a file and save the transcript. True once it is on disk."""
    body = _transcript_text(app)
    # Counted with the body, before the dialog: a running session can add
    # lines while it is open, and those must stay "unsaved".
    lines = getattr(app, "live_lines", None)
    count = len(lines or [])
    active = getattr(app, "live_session", None)
    if not body:
        show_error(app, _("Nothing to save"),
                   _("The live transcript is empty."))
        return False
    # Keep the pre-dialog snapshot intact, including when Clear or another
    # session runs inside the platform's nested file-dialog loop.
    segments = [dict(row) for row in getattr(app, "_live_segments", [])]
    exports: dict[str, str] = {}
    if segments and len(segments) == count:
        exports = {suffix: fmt for fmt, suffix in viewer_exports.SIBLING_FILES if suffix != ".txt"}
        exports.update({".json": "json", ".pdf": "pdf", ".html": "html"})
    path = filedialog.asksaveasfilename(
        parent=app, title=_("Save live transcript"),
        defaultextension=".txt",
        filetypes=[(_("Text file"), "*.txt"),
                   *((fmt.upper(), "*" + suffix) for suffix, fmt in exports.items()),
                   (_("All files"), "*.*")],
        initialfile="live-transcript.txt",
    )
    if not path:
        return False
    reservations: list[tuple[Any, str]] = []
    try:
        # A chunk still being initialized has no stable revision yet. Bind
        # only that name to its writer before reservation waits for it.
        from core.live import LiveSession

        owners = [getattr(app, "live_session", None)]
        owners.extend(s for s, _ in getattr(app, "_live_held", []) or [])
        _check_dual_target(app, owners, path)
        writers = [chunk for owner in owners if isinstance(owner, LiveSession)
                   and (chunk := owner.pending_chunk) is not None]
        unstable_chunk = False
        try:
            previous = _save_revision(path)
        except OSError:
            if not any(chunk.targets(path) for chunk in writers):
                raise
            unstable_chunk = True
            previous = None
        reservations = _reserve_save_target(app, path)
        pending = next((chunk for chunk in writers if chunk.targets(path)), None)
        if pending and (previous is not None or unstable_chunk):
            completed = _save_revision(path)
            # Cleanup may already have retired it. In that case publish
            # exclusively, just as for any new name.
            if completed is not None and (
                (previous is not None and previous[:2] != completed[:2])
                or not pending.matches(*completed)
            ):
                raise FileExistsError(_("The selected file changed. Choose it again."))
            previous = completed
        aliases = _session_aliases(app, path)
        target = Path(path)
        if recording_recovery.has_marker(target.parent):
            if (target.name.casefold() == recording_recovery.MARKER
                    or target.suffix.casefold() == ".wav"
                    or not any(s is not None and s.owns_recording_folder(target.parent) for s in owners)):
                raise OSError("Choose a transcript file outside the recording session")
        # The dialog can run a nested event loop. A session may have
        # finished, started or produced another sentence while it was open.
        sessions = [active, getattr(app, "live_session", None), getattr(app, "_live_startup", None)]
        for session in sessions:
            recording = getattr(session, "recording_path", "")
            if isinstance(recording, str) and recording and (
                os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(recording))
            ):
                raise OSError("Choose a different filename. This file contains the live recording.")
        sessions.extend(s for s, _ in getattr(app, "_live_held", []) or []
                        if getattr(s, "unreported_text_events", 0)
                        or getattr(s, "cleared_unsaved_text", False))
        for session in sessions:
            separate = getattr(session, "separate_journal", None)
            if callable(separate):
                separate(path)
        fmt = next((fmt for suffix, fmt in exports.items() if path.lower().endswith(suffix)), None)
        # No single media file represents the shared timeline. Resolving
        # a placeholder relative name would also expose the working folder.
        if fmt == "html":
            from core.writers.html_transcript import build_page

            output = build_page(segments, audio_href=None).encode("utf-8")
        else:
            output = viewer_exports.render_bytes(fmt, segments, "") if fmt else body + "\n"
        _save_text_atomically(path, output, previous=previous)
    except Exception as e:
        for session, reserved_path in reservations:
            session.unprotect_path(reserved_path)
        for held, _mark in getattr(app, "_live_held", None) or []:
            app.log(f"Live: could not save the transcript. Kept the recording in {held.work_dir}")
        show_error(app, _("Could not save the transcript"),
                   _("Writing {file} failed.", file=os.path.basename(path)), detail=str(e))
        return False
    for session, artifact in aliases:
        session.protect_path(artifact)
    if (getattr(app, "live_lines", None) is lines
            and getattr(app, "_live_segments", [])[:len(segments)] == segments):
        app._live_saved_count = max(getattr(app, "_live_saved_count", 0), count)
    _note_saved_path(app, path)
    app.log(for_person(_("Saved {name}", name=str(path)), detail=f"Live transcript saved to {path}"))
    if getattr(output, "missing_glyphs", False):
        app.log(for_person(font_warning(), problem=True))
    _release_saved(app)
    return True


def _confirm_dictation_exit(app: Any) -> bool:
    from tkinter import messagebox

    dictation = getattr(app, "dictation", None)
    if not dictation:
        return True
    pause_if_idle = getattr(dictation.session, "pause_if_idle", None)
    if not dictation.unsent and (not pause_if_idle or pause_if_idle()):
        return True
    if not messagebox.askyesno(
        _("Hold to dictate"),
        _("Exiting discards unfinished and unsent dictation. To keep it, choose No, "
          "then use Copy unsent on the Live tab.\n\nExit anyway?"),
        parent=app, default="no",
    ):
        return False
    dictation.close()
    return True


def save_before_exit(app: Any) -> bool:
    """Exit hook: offer to save unsaved live text. False = cancel the exit.

    The transcript lives only in the widget, and closing the window or
    the tray's Exit used to drop it without a word.
    """
    app._live_exit_discard = False
    app._live_exit_prefix = None
    from tkinter import messagebox

    if not has_unsaved_transcript(app):
        return _confirm_dictation_exit(app)
    visible = (app.live_lines, len(app.live_lines))
    answer = messagebox.askyesnocancel(
        _("Unsaved live transcript"),
        _("The Live tab has a transcript that was not saved.\n\n"
          "Save it before exiting?"),
        parent=app,
    )
    if answer is None or (answer and not _save(app)):
        return False
    if not _confirm_dictation_exit(app):
        return False
    if answer is False:
        app._live_exit_discard = True
        app._live_exit_prefix = visible
    return True


def autosave_unsaved_transcript(app: Any, *, first: int = 0) -> str:
    """Write unsaved live text to a file without asking; returns its path.

    The last line of defence at exit: lines that arrived after the exit
    question (the tail of a running session) or an exit path that never
    asked. Goes to the download folder when one is set, else to the
    app's data folder, and the path is logged.
    """
    if not has_unsaved_transcript(app):
        return ""
    body = _transcript_text(app, first=first)
    folder = str(app.app_config.get("download_folder") or "").strip()
    if not folder or not os.path.isdir(folder):
        from core.config import user_data_dir

        folder = str(user_data_dir() / "live-transcripts")
    stem = f"live-transcript-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        directory = Path(folder)
        if recording_recovery.has_marker(directory):
            raise OSError("Cannot autosave inside a recording session")
        new_directory = not directory.is_dir()
        os.makedirs(folder, exist_ok=True)
        path = _save_text_atomically(str(directory / f"{stem}.txt"), body + "\n", autosave=True)
        if new_directory:
            recording_recovery.sync_directory(directory.parent)
    except Exception:  # noqa: BLE001 - OSError, or an encoding error in the text
        logger.exception("Autosaving the live transcript failed")
        return ""
    app._live_saved_count = len(getattr(app, "live_lines", []) or [])
    _note_saved_path(app, path)
    _release_saved(app)
    logger.info("Live transcript autosaved to %s", path)
    try:
        app.log(f"Live transcript autosaved to {path}")
    except Exception:  # noqa: BLE001
        logger.debug("Could not log the autosave", exc_info=True)
    return path


def _copy(app: Any) -> None:
    body = _transcript_text(app)
    if not body:
        return
    try:
        app.clipboard_clear()
        app.clipboard_append(body)
    except Exception:  # noqa: BLE001
        logger.debug("Clipboard copy failed", exc_info=True)


def _clear(app: Any) -> None:
    # Clearing only changes the visible transcript. Keep the journal for
    # unsaved lines removed here, even if a later save covers newer lines.
    session = getattr(app, "live_session", None)
    sessions = [session, *(s for s, _mark in getattr(app, "_live_held", []) or [])]
    for candidate in sessions:
        retry = getattr(candidate, "retry_journal", None)
        if callable(retry) and not retry():
            # The displayed sentences may still be the only complete copy.
            app.log("Live: could not write the recovery journal. Save the transcript before clearing.")
            app.live_status_var.set(_("Could not save the transcript"))
            return
    _expire_take(app)
    _show_draft(app, "")
    if session is not None and callable(clear := getattr(session, "clear_draft", None)):
        clear()
    _stop_obs(app)
    _close_phones(app)
    app._live_languages = []
    if session is not None:
        visible_start = getattr(app, "_live_session_start_line", 0)
        saved_count = getattr(app, "_live_saved_count", 0)
        if len(app.live_lines) > max(visible_start, saved_count):
            session.cleared_unsaved_text = True
    _log_pending_marks(app)
    app._live_cues = {}
    if session is not None or getattr(app, "_live_startup", None) is not None:
        app._live_session_start_line = 0
    else:
        # There is no take to share. A fresh QR code belongs to the next one.
        app.__dict__.pop("_live_session_start_line", None)
    for session, _mark in getattr(app, "_live_held", None) or []:
        # The recorder holds bound callbacks to the session. Dropping the
        # list alone leaves a cycle and keeps the marker locked until GC.
        leave = getattr(session, "leave_for_recovery", None)
        if callable(leave):
            leave()
        try:
            app.log(f"Live: cleared; the unsaved text of an earlier session stays in {session.work_dir}")
        except Exception:  # noqa: BLE001
            logger.debug("Could not log the kept session", exc_info=True)
    app._live_held = []
    app._live_decorations = {}
    app._live_speaker_count = 0
    app.live_lines = []
    app._live_segments = []
    app._live_offset = 0.0
    app._live_saved_count = 0
    try:
        if isinstance(app.live_text, ReadingText):
            app.live_text.clear_text()
        else:
            app.live_text.delete("1.0", "end")
    except Exception:  # noqa: BLE001
        logger.debug("Could not clear the live transcript", exc_info=True)
    _refresh_captions(app)
