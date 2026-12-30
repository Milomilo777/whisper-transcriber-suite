"""Opt-in microphone dictation on the Live tab."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any

from app.i18n import _, plain
from app.services.dictation import Microphone, Session
from app.services.dictation_win import KEYS
from app.theme import tokens
from app.widgets.tooltip import bind_tooltip


class Controls:
    def __init__(self, app: Any, parent: Any):
        self.app = app
        self.session: Session | None = None
        self.last = ""
        self.unsent: dict[object, str] = {}
        self.previous_source = ""
        self.error = ""
        self.memory: int | None = None
        self.frame = row = ttk.Frame(parent)
        self.enabled = tk.BooleanVar(row)
        self.check = ttk.Checkbutton(row, text=_("Hold to dictate"), variable=self.enabled,
                                     command=self.toggle)
        self.check.pack(side="left")
        bind_tooltip(self.check, self.memory_tip)
        self.key = ttk.Combobox(row, state="readonly", values=list(KEYS), width=13)
        saved = str(app.app_config.get("dictation_key"))
        self.preferred = saved if saved in KEYS else "F9"
        self.key.set(self.preferred)
        self.key.pack(side="left", padx=tokens.SPACE_SM)
        self.key.bind("<<ComboboxSelected>>", self.save)
        self.copy = ttk.Button(row, text=_("Copy last"), command=lambda: self.copy_text(self.last),
                               state="disabled")
        self.copy.pack(side="left")
        self.pending = ttk.Button(row, text=_("Copy unsent"), command=self.copy_unsent)
        self.pending.pack(side="left", padx=tokens.SPACE_SM)
        self.pending.configure(state="disabled")
        self.notice = ttk.Label(row)
        self.notice.pack(side="left", fill="x", expand=True)
        row.bind("<Destroy>", lambda _event: self.close())

    def memory_tip(self) -> str:
        if self.session:
            return _("Model stays loaded · {mb} MiB RAM", mb=self.memory or "?")
        return _("The model stays loaded while dictation is on.")

    def save(self, _event: Any) -> None:
        from app.widgets.live_tab import _save_config
        self.app.app_config["dictation_key"] = self.key.get()
        _save_config(self.app)

    def close(self) -> None:
        if self.session:
            self.session.stop.set()

    def copy_unsent(self) -> None:
        if self.unsent and self.copy_text(" ".join(self.unsent.values())):
            self.unsent.clear()
            self.pending.configure(state="disabled")

    def copy_text(self, text: str) -> bool:
        try:
            self.app.clipboard_clear()
            self.app.clipboard_append(text)
            return True
        except tk.TclError:
            self.app.live_status_var.set(_("Could not copy the transcript."))
            return False

    def toggle(self) -> None:
        from app.widgets import live_tab
        if self.session:
            self.close()
            self.check.configure(state="disabled")
            return
        self.enabled.set(False)
        if not self.app.live_start_btn.instate(["disabled"]):
            live_tab._check_model_language(self.app, self.begin)

    def busy(self, on: bool) -> None:
        app = self.app
        for widget in (app.live_start_btn, app.live_refresh_btn, app.live_model_btn, app.live_keep_check,
                       app.live_model_dl_btn):
            widget.configure(state="disabled" if on else "normal")
        for widget in (app.live_device_combo, app.live_source_combo, app.live_lang_combo, self.key):
            widget.configure(state="disabled" if on else "readonly")

    def begin(self) -> None:
        from app.widgets import live_tab
        app = self.app
        if self.session or app.live_start_btn.instate(["disabled"]):
            return
        config = dict(app.app_config)
        language = live_tab._selected_language_code(app)
        entry = app.entry_file
        device = live_tab._selected_device_index(app)
        selected = app.live_device_var.get()
        if not selected:
            live_tab._reveal_options(app)
            app.live_device_combo.focus_set()
            return
        mic = Microphone(device, getattr(app, "live_device_keys", {}).get(selected))

        def load() -> Any:
            from app.services.live_service import LiveTranscriber
            from core import live_model as lm
            hardware = live_tab._live_device(config) if config.get("live_model") == lm.LIVE_AUTO else "cpu"
            slug = lm.resolve_live_slug(config, language, hardware)
            effective = lm.live_model_config(config, slug) if slug else config
            if not effective:
                raise ValueError("Model unavailable")
            return LiveTranscriber(entry, language=language, model_slug=slug, dictation=True,
                                   expected_main=lm.main_model_identity(effective))

        labels = {"listen": _("Listening…"), "busy": _("Transcribing…"),
                  "copy": _("Copy"), "empty": _("No speech detected"),
                  "mic": _("Check your microphone."), "failed": _("Dictation failed."),
                  "reason": _("{reason} · Copy"),
                  "password": _("Password field"), "readonly": _("Read-only field"),
                  "disabled": _("Field disabled"), "rights": _("That program runs as administrator"),
                  "own": _("Click in another program"),
                  "focus": _("Another window is active"), "locked": _("Screen locked"),
                  "timeout": _("No answer from that program"), "interrupted": _("Dictation interrupted"),
                  "incomplete": _("Text may be incomplete"), "unsupported": _("Some characters not accepted")}
        self.error = ""
        self.preferred = self.key.get()
        self.session = Session(KEYS[self.preferred], mic, load, {k: plain(v) for k, v in labels.items()})
        self.previous_source = app.live_source_var.get()
        app.live_source_var.set(live_tab._SOURCE_MIC)
        live_tab._sync_device_state(app)
        app.live_keep_var.set(False)
        self.enabled.set(True)
        self.busy(True)
        app.live_status_var.set(_("Loading the speech model…"))
        self.session.thread.start()
        self.frame.after(80, self.poll)

    def poll(self) -> None:
        from app.widgets import live_tab
        session = self.session
        if not session:
            return
        alive = session.thread.is_alive()
        status = self.app.live_status_var
        while not session.events.empty():
            event, value = session.events.get()
            if event == "text":
                self.last = value
                self.copy.configure(state="normal")
            elif event == "unsent":
                ticket, text = value
                self.unsent[ticket] = text
                self.pending.configure(state="normal")
            elif event == "copy":
                # The edge note belongs to one utterance. Only the explicit
                # Copy unsent button can combine earlier private dictations.
                if value in self.unsent and self.copy_text(self.unsent[value]):
                    del self.unsent[value]
                    if not self.unsent:
                        self.pending.configure(state="disabled")
            elif event == "key":
                actual = next(key for key, vk in KEYS.items() if vk == value)
                if actual != self.preferred:
                    self.key.set(actual)
                    self.notice.configure(text=_("{key} unavailable.", key=self.preferred))
            elif event == "ready":
                self.memory = value
                status.set(_("Hold {key} and speak. The text appears at your cursor.", key=self.key.get()))
            elif event == "error":
                self.error = {"model": _("Choose a downloaded Whisper model in More options."),
                              "failed": _("Dictation failed."),
                              "lost": _("Some dictation was lost. Use Copy unsent for any recovered text."),
                              "key": _("{key} unavailable. No free key found.", key=self.preferred),
                              "mic": _("Check your microphone.")}[value]
        if alive:
            if session.stop.is_set():
                self.check.configure(state="disabled")
                self.enabled.set(False)
                status.set(_("Transcribing…"))
            self.frame.after(80, self.poll)
        else:
            self.session = None
            self.memory = None
            self.key.set(self.preferred)
            self.notice.configure(text="")
            self.enabled.set(False)
            self.check.configure(state="normal")
            self.busy(False)
            self.app.live_source_var.set(self.previous_source)
            live_tab._sync_device_state(self.app)
            status.set(self.error or _("Idle."))
