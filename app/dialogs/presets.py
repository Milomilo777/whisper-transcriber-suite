"""Save, apply and remove local transcription presets."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Any

from app.dpi import place_over, px
from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label, transcribe_language_names
from app.i18n import N_, _, translate
from app.widgets.tooltip import help_icon
from core import distribution
from core.config import LoadedConfig, _persistable_model_path, save_config
from core.model_manager import catalog_resolve_entry
from core.presets import PresetChangedError, PresetStore, capture_settings, valid_name
from core.task_settings import with_disk_tuning

if TYPE_CHECKING:
    from app.app import App

# What core.presets raises, for the extractor; core has no translation.
_CORE_ERRORS = (
    N_("Use a preset name of 1 to 80 characters without control characters."),
    N_("The preset file is too large."),
    N_("The preset file is invalid; it has been left unchanged."),
    N_("The preset file is full; delete an unused preset first."),
    N_("A preset with this name already exists."),
    N_("This preset no longer exists."),
)


def current_settings(app: App) -> dict[str, Any]:
    settings = capture_settings(with_disk_tuning(app.app_config))
    settings["language"] = app.transcribe_lang_var.get()
    # Visible controls are authoritative, including a choice just made this session.
    settings["word_timestamps"] = bool(app.word_timestamps_var.get())
    settings["translate_to_english"] = bool(app.translate_var.get())
    settings["diarization_enabled"] = bool(app.diarization_var.get())
    if not app._engine_uses_whisper_model() or _persistable_model_path(app.app_config):
        settings.pop("whisper_model", None)
    return settings


def apply_settings(app: App, settings: dict[str, Any]) -> None:
    """Save before changing visible state; do not interrupt an active transcription."""
    if any(worker.get("task") is not None for worker in app.transcription_service.active_workers()):
        raise ValueError(_("Wait for running transcriptions to finish before applying a preset."))
    cleaned = capture_settings(settings)
    # A copied preset must not re-enable unavailable components.
    for key in distribution.runtime_overrides():
        cleaned.pop(key, None)
    language = cleaned.pop("language", None)
    if language == "Automatic":
        language = "Auto"
    if language not in (None, "Auto") and language not in transcribe_language_names(
            app.app_config.get("transcribe_backend")):
        if language in dict(SUBTITLE_LANGUAGES):
            raise ValueError(_("Unavailable: {reason}", reason=subtitle_language_label(language)))
        raise ValueError(_("This preset has an unknown language."))
    candidate = app.app_config.copy()
    slug = cleaned.get("whisper_model")
    if slug is not None:
        if not app._engine_uses_whisper_model():
            raise ValueError(_("This preset includes a Whisper model. Select a compatible Whisper engine first."))
        entry = catalog_resolve_entry(candidate, slug)
        if entry is None:
            raise ValueError(_("The preset's Whisper model is no longer in the model catalog."))
        candidate["model"] = entry
        candidate["model_path"] = ""
        if slug != candidate.get("whisper_model"):
            candidate["model_choice"] = "manual"
    candidate.update(cleaned)
    if isinstance(candidate, LoadedConfig) and candidate._config_baseline is not None:
        # Apply is an explicit choice even for values equal to this window's
        # baseline. Keep the normal merge for everything outside the preset.
        for key in cleaned:
            candidate._config_baseline.pop(key, None)
        if slug is not None:
            candidate._config_baseline.pop("model", None)
            candidate._config_baseline.pop("model_path", None)
    save_config(candidate)
    app.app_config.update(candidate)
    if isinstance(app.app_config, LoadedConfig) and isinstance(candidate, LoadedConfig):
        app.app_config._config_baseline = candidate._config_baseline
    if slug is not None:
        # An explicit model replaces the previous Accuracy-level intent.
        app._accuracy_picked_level = None
    # Idle workers snapshot configuration at spawn. Retire them for the next run.
    app.transcription_service.stop_all()
    for key, variable in (
        ("word_timestamps", app.word_timestamps_var),
        ("translate_to_english", app.translate_var),
        ("diarization_enabled", app.diarization_var),
        ("vad_enabled", app.vad_enabled_var),
        ("hotwords", app.hotwords_var),
    ):
        if key in cleaned:
            variable.set(cleaned[key])
    if "diarization_num_speakers" in cleaned:
        count = cleaned["diarization_num_speakers"]
        app.diarization_speakers_var.set("Auto" if count == -1 else str(count))
    if language is not None:
        app.transcribe_lang_var.set(language)
    app._sync_diarization_speakers_option()
    app._refresh_model_selector()
    app._sync_translate_option()
    app._refresh_language_model_hint()
    app._refresh_accuracy_row()


class PresetsDialog(tk.Toplevel):
    def __init__(self, app: App) -> None:
        super().__init__(app)
        self.app = app
        self.store = PresetStore()
        self.title(_("Transcription presets"))
        self.transient(app)
        self.columnconfigure(0, weight=1)
        self.name_var = tk.StringVar(self)
        picker = ttk.Frame(self)
        picker.grid(row=1, column=0, padx=16, pady=(16, 8), sticky="ew")
        picker.columnconfigure(0, weight=1)
        self.combo = ttk.Combobox(picker, textvariable=self.name_var, width=45)
        self.combo.grid(row=0, column=0, sticky="ew")
        help_icon(picker, _(
            "Save current transcription options, language and catalog Whisper model.\n"
            "Engine, hardware, folders, accounts and network settings stay as they are.\n"
            "Custom model paths are excluded. Prompts and hotwords are saved locally."
        )).grid(row=0, column=1, padx=(8, 0))
        self._entries: dict[str, dict[str, Any]] = {}
        self.name_var.trace_add("write", self._show_details)
        self.details_var = tk.StringVar(self, value=_("Choose a preset to see its settings, or type a new name."))
        ttk.Label(self, textvariable=self.details_var, wraplength=px(520), justify="left").grid(
            row=2, column=0, padx=16, pady=8, sticky="w")
        buttons = ttk.Frame(self)
        buttons.grid(row=3, column=0, padx=16, pady=12, sticky="ew")
        # Apply and Delete need a saved preset (_show_details).
        self._apply_button = ttk.Button(buttons, text=_("Apply"), command=self._apply)
        self._delete_button = ttk.Button(buttons, text=_("Delete"), command=self._delete)
        for button in (self._apply_button, ttk.Button(buttons, text=_("Save current"), command=self._save),
                       self._delete_button, ttk.Button(buttons, text=_("Close"), command=self.destroy)):
            button.pack(side="left", padx=4)
            button.lift()  # Tab in the order shown
        self.bind("<Escape>", lambda _event: self.destroy())
        self._refresh()
        self.grab_set()
        place_over(self, app)

    def _error(self, error: Exception) -> None:
        # apply_settings and this dialog raise translated texts: those pass through unchanged.
        message = translate(str(error))
        if isinstance(error, PresetChangedError):
            message = self.store.path.name + "\n" + _("The selected file changed. Choose it again.")
        messagebox.showerror(_("Preset not changed"), message, parent=self)

    def _refresh(self) -> None:
        try:
            self._entries = self.store.load()
            self.combo.configure(values=sorted(self._entries, key=str.casefold))
            self._show_details()
        except (ValueError, OSError) as error:
            self._error(error)

    def _show_details(self, *_args: object) -> None:
        # The combobox is editable. Use the last refresh for keystrokes
        # and check the saved revision again before applying the preview.
        try:
            settings = self._entries.get(self.name_var.get())
            for button in (self._apply_button, self._delete_button):
                button.state(["disabled"] if settings is None else ["!disabled"])
            if settings is None:
                self.details_var.set(_("Choose a preset to see its settings, or type a new name."))
                return
            self.details_var.set(_(
                "Language: {language}\nWhisper model: {model}\nOutput formats: {formats}\n"
                "Saved transcription options: {count}",
                language=settings.get("language", _("Current")),
                model=settings.get("whisper_model", _("Current")),
                formats=", ".join(settings.get("output_formats", [])) or _("Current"),
                count=len(settings),
            ))
        except (ValueError, OSError) as error:
            self._error(error)

    def _save(self) -> None:
        try:
            name = valid_name(self.name_var.get())
            previous = self._entries.get(name)
            if previous is not None and not messagebox.askyesno(_("Replace preset?"),
                    _("Replace this preset with the current transcription settings?"), parent=self, default="no"):
                return
            self.store.save(name, current_settings(self.app), replace=previous is not None, expected=previous)
            self.name_var.set(name)
        except (ValueError, OSError) as error:
            self._error(error)
        self._refresh()

    def _apply(self) -> None:
        try:
            settings = self.store.load().get(self.name_var.get())
            if settings != self._entries.get(self.name_var.get()):
                self._refresh()
                raise PresetChangedError("Preset changed before application")
            if settings is None:
                raise ValueError(_("Choose a saved preset first."))
            apply_settings(self.app, settings)
            self.destroy()
        except (ValueError, OSError) as error:
            self._error(error)

    def _delete(self) -> None:
        try:
            name = self.name_var.get()
            previous = self._entries.get(name)
            if previous is None:
                raise ValueError(_("Choose a saved preset first."))
            if not messagebox.askyesno(_("Delete preset?"), _("Delete this saved preset?"), parent=self, default="no"):
                return
            self.store.delete(name, expected=previous)
            self.name_var.set("")
            self._refresh()
            self.details_var.set(_("Preset deleted. Current transcription settings are unchanged."))
        except (ValueError, OSError) as error:
            self._error(error)
            self._refresh()
