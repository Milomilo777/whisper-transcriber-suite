"""Explicit per-take OBS output. Only the Tk thread touches this window."""
from __future__ import annotations

import secrets
import threading
import tkinter as tk
from tkinter import ttk
from tkinter.font import nametofont
from typing import Any

from app import rtl_layout
from app.i18n import _
from app.theme import tokens
from core.obs_captions import Sender, capture_time


class ObsWindow:
    def __init__(self, app: Any):
        self.app = app
        self.sender: Sender | None = None
        self.window = win = tk.Toplevel(app.live_obs_btn)
        win.transient(app.live_obs_btn.winfo_toplevel())
        win.title(_("Send captions to OBS"))
        win.bind("<Escape>", lambda _event: win.destroy())
        win.bind("<Destroy>", lambda event: self.close() if event.widget is win else None)
        pad = tokens.SPACE_MD
        frame = ttk.Frame(win, padding=pad)
        frame.pack(fill="both", expand=True)
        width = min(nametofont("TkDefaultFont").measure("0") * 70, win.winfo_screenwidth() - 4 * pad)

        def note(text: str) -> ttk.Label:
            label = ttk.Label(frame, text=text, wraplength=width, justify="left")
            label.pack(fill="x", pady=tokens.SPACE_XS)
            return label

        note(_("In OBS, enable WebSocket Server (Tools, port 4455) and start streaming. "
               "Tests and captions can go live even in Work Offline."))
        note(_("WebSocket password (saved unencrypted on this computer)"))
        self.password = ttk.Entry(frame, show="•")
        rtl_layout.keep_ltr(self.password)
        self.password.insert(0, app.app_config.get("obs_password", ""))
        self.password.pack(fill="x")
        actions = ttk.Frame(frame)
        self.test = ttk.Button(actions, text=_("Test captions"), command=lambda: self.start(test=True))
        self.test.pack(side="left", padx=pad)
        note(_("Captions arrived about 9 seconds late in tests. OBS Stream Delay (14 seconds) can help. Timing varies."))
        self.send = ttk.Button(actions, text=_("Send captions to OBS"), command=self.start, style="Accent.TButton")
        self.send.pack(side="left")
        actions.pack(pady=tokens.SPACE_XS)
        note(_("CC shows only basic Latin letters. For Persian, Arabic, Chinese, Japanese or other scripts, "
               "start the overlay and paste its link into an OBS Browser Source. Everyone sees it."))
        self.browser = ttk.Button(frame, text=_("Start overlay and copy link"), command=lambda: self.start(overlay=True))
        self.browser.pack(pady=tokens.SPACE_XS)
        self.link = ttk.Entry(frame, state="readonly")
        rtl_layout.keep_ltr(self.link)
        self.link.pack(fill="x")
        self.status = note("")
        self.stop_btn = ttk.Button(frame, text=_("Stop sending"), command=self.stop, state="disabled")
        self.stop_btn.pack()
        self.save_failed = threading.Event()
        self.save_note = note("")
        rtl_layout.mirror_tree(win)
        self.timer = self.window.after(150, self.poll)

    def _remember(self, name: str, value: str) -> None:
        config = self.app.app_config
        if config.get(name, "") == value:
            return
        config[name] = value

        def save() -> None:
            try:
                from core.config import save_config
                save_config(config)
            except Exception:
                self.save_failed.set()

        threading.Thread(target=save, daemon=True, name="obs-settings").start()

    def start(self, *, test: bool = False, overlay: bool = False) -> None:
        if self.sender:
            if overlay and self.sender.url:
                self._copy()
            return
        if getattr(self.app, "_live_draining", False) or getattr(self.app, "_live_startup", None):
            self.status.configure(text=_("Live is busy. Wait, then try again."))
            return
        out = self.sender = Sender()
        session = self.app.live_session
        if session:
            out.arm(session.generation, capture_time(session))
        key = ""
        if overlay:
            key = self.app.app_config.get("obs_overlay_key") or secrets.token_urlsafe(24)
            self._remember("obs_overlay_key", key)
        self._controls(True)
        self.status.configure(text=_("Connecting…"))
        threading.Thread(target=out.run, args=(self.password.get(), test, key),
                         daemon=True, name="obs-captions").start()

    def _controls(self, busy: bool) -> None:
        for control in (self.password, self.test, self.send, self.browser):
            control.configure(state="disabled" if busy else "normal")
        self.stop_btn.configure(state="normal" if busy else "disabled")

    def _copy(self) -> None:
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(self.link.get())
        except tk.TclError:
            self.link.selection_range(0, "end")

    def poll(self) -> None:
        if self.save_failed.is_set():
            self.save_note.configure(text=_("Could not save settings."))
        out = self.sender
        if out:
            if out.verified:
                self._remember("obs_password", self.password.get())
            if out.url and not self.link.get():
                self.link.configure(state="normal")
                self.link.insert(0, out.url)
                self.link.configure(state="readonly")
                self.browser.configure(state="normal", text=_("Copy overlay link"))
                self._copy()
            state = out.state
            if state == "waiting":
                self.status.configure(text=_("Waiting for Browser Source. Refresh it in OBS."))
            elif state == "sending":
                message = _("Sending captions to OBS") if self.app.live_session else _("Keep this window open and start listening.")
                if out.unsupported:
                    message = _("Unsupported text skipped. Stop sending and start the overlay.")
                elif out.missed:
                    message = _("Some captions skipped. Save the transcript as SRT.")
                self.app.live_obs_btn.configure(text=_("OBS captions on"))
                self.status.configure(text=message)
            elif state != "connecting":
                self.stop()
                self.status.configure(text={
                    "tested": _("Test sent. Check CC in the player."),
                    "reader_lost": _("Browser Source disconnected. Start the overlay again."),
                    "stream": _("Start streaming in OBS, then try again."),
                    "password": _("Check the WebSocket password in OBS."),
                    "lost": (_("Overlay unavailable. Check port 4456.") if out.overlay else
                             _("Disconnected. Check OBS and port 4455, then try again.")),
                }[state])
        self.timer = self.window.after(150, self.poll)

    def stop(self) -> None:
        if self.sender:
            self.sender.stop()
            self.sender = None
        self.app.live_obs_btn.configure(text=_("Send captions to OBS"))
        self._controls(False)
        self.browser.configure(text=_("Start overlay and copy link"))
        self.link.configure(state="normal")
        self.link.delete(0, "end")
        self.link.configure(state="readonly")
        self.status.configure(text="")

    def close(self) -> None:
        self.window.after_cancel(self.timer)
        if self.sender:
            self.sender.stop()
        self.app._live_obs = None
        if self.app.live_obs_btn.winfo_exists():
            self.app.live_obs_btn.configure(text=_("Send captions to OBS"))
