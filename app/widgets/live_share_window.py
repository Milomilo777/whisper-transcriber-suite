"""A private caption link, active only while this window is open."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any

from app import rtl_layout
from app.dpi import scaled
from app.i18n import _
from app.theme import tokens
from core.live_share import CaptionShare
from core.phone_link import qr_png_base64


class PhoneWindow:
    def __init__(self, app: Any):
        self.app = app
        self.share = CaptionShare()
        self.closed = threading.Event()
        self.result: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self.window = win = tk.Toplevel(app)
        win.title(_("Show on phones"))
        win.transient(app)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _event: self.close())
        win.bind("<Destroy>", lambda event: self.close() if event.widget is win else None)
        pad = tokens.SPACE_MD
        self.note = ttk.Label(win, wraplength=scaled(win, 380), text=_(
            "Scan on the same Wi-Fi. Anyone with this link can read this session’s captions."
        ))
        self.note.pack(padx=pad, pady=pad)
        self.qr = ttk.Label(win)
        self.qr.pack()
        self.link = ttk.Entry(win, state="readonly", width=44)
        rtl_layout.keep_ltr(self.link)
        self.link.pack(fill="x", padx=pad, pady=pad)
        self.copy = ttk.Button(win, text=_("Copy phone link"), command=self._copy, state="disabled")
        self.copy.pack(pady=(0, pad))
        ttk.Button(win, text=_("Stop sharing"), command=self.close).pack(pady=(0, pad))
        self.hint = ttk.Label(win, wraplength=scaled(win, 380), text=_(
            "If the page won’t open, check your firewall. Guest Wi-Fi may block connections."
        ))
        rtl_layout.mirror_tree(win)
        self.deadline = 0.
        self.started = 0.
        self.hinted = False
        self.timer = win.after(100, self._poll)
        try:
            threading.Thread(target=self._start, daemon=True, name="live-share-start").start()
        except RuntimeError:
            self.result.put(None)

    def _start(self) -> None:
        try:
            if self.closed.is_set():
                return
            self.share.start()
            self.result.put(qr_png_base64(self.share.url, scale=6, border=4))
        except Exception:
            self.share.stop()
            self.result.put(None)
        finally:
            if self.closed.is_set():
                self.share.stop()

    def _copy(self) -> None:
        self.window.clipboard_clear()
        self.window.clipboard_append(self.share.url)

    def _poll(self) -> None:
        if self.deadline and time.monotonic() >= self.deadline:
            self.close()
            return
        try:
            image = self.result.get_nowait()
        except queue.Empty:
            pass
        else:
            if image is None:
                self.note.configure(text=_("Could not start web access"))
                return
            self.started = time.monotonic()
            self.link.configure(state="normal")
            self.link.insert(0, self.share.url)
            self.link.configure(state="readonly")
            self.copy.configure(state="normal")
            if image:
                self.photo = tk.PhotoImage(master=self.window, data=image)
                self.qr.configure(image=self.photo)
        if self.share.connected.is_set():
            if self.hinted:
                self.hint.pack_forget()
                self.hinted = False
        elif self.started and not self.hinted and time.monotonic() - self.started >= 20:
            self.hint.pack(padx=tokens.SPACE_MD, pady=tokens.SPACE_MD)
            self.hinted = True
        self.timer = self.window.after(250, self._poll)

    def publish(self, text: str, language: str) -> None:
        self.share.publish(text, language)

    def stopped(self) -> None:
        self.deadline = time.monotonic() + 180

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        self.app._live_phones = None
        try:
            threading.Thread(target=self.share.stop, daemon=True, name="live-share-stop").start()
        except RuntimeError:
            self.share.stop()
        try:
            self.window.after_cancel(self.timer)
            self.window.destroy()
        except tk.TclError:
            pass
