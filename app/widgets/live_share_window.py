"""A private caption link, kept until sharing ends."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any
from urllib.parse import urlsplit

from app import rtl_layout
from app.dpi import fit_size, scaled
from app.i18n import _
from app.theme import tokens
from core.live_share import CaptionShare
from core.phone_link import qr_png_base64


def _sharing_note() -> str:
    return _("Connect to the same Wi-Fi and scan the code. Anyone with the link can read this session’s captions. "
             "Starting another session ends the link.")


class PhoneWindow:
    def __init__(self, app: Any):
        self.app = app
        self.share = CaptionShare()
        self.closed = threading.Event()
        self.result: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self.window = win = tk.Toplevel(app)
        win.title(_("Show on phones"))
        win.transient(app)
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        win.bind("<Escape>", lambda _event: win.withdraw())
        win.bind("<Destroy>", lambda event: self.close() if event.widget is win else None)
        pad = tokens.SPACE_MD
        self.note = ttk.Label(win, wraplength=scaled(win, 380), text=_sharing_note())
        self.note.pack(padx=pad, pady=pad)
        self.network = ttk.Combobox(win, state="readonly")
        rtl_layout.keep_ltr(self.network)
        self.network.bind("<<ComboboxSelected>>", self._switch)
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
        win.after_idle(self._fit_controls)
        self.deadline = 0.
        self.started = 0.
        self.hinted = False
        self.timer_owner = win
        self.timer = win.after(100, self._poll)
        self._launch("")

    def _fit_controls(self) -> None:
        win = self.window
        win.minsize(*fit_size(win, win.winfo_reqwidth(), win.winfo_reqheight()))

    def _switch(self, _event: Any) -> None:
        address = self.network.get()
        if address == urlsplit(self.share.url).hostname:
            return
        self.network.configure(state="disabled")
        self.copy.configure(state="disabled")
        self.link.configure(state="normal")
        self.link.delete(0, "end")
        self.link.configure(state="readonly")
        self.qr.configure(image="")
        self.started = 0.
        if hasattr(self.app, "live_phone_btn"):
            self.app.live_phone_btn.configure(text=_("Show on phones"))
        self._launch(address)

    def _launch(self, address: str) -> None:
        try:
            threading.Thread(target=self._start, args=(address,), daemon=True, name="live-share-start").start()
        except RuntimeError:
            self.result.put(None)

    def _start(self, address: str) -> None:
        try:
            if self.closed.is_set():
                return
            if address:
                self.share.stop(keep_lines=True)
            self.share.start(address)
            self.result.put(qr_png_base64(self.share.url, scale=6, border=4))
        except Exception:
            self.share.stop(keep_lines=True)
            self.result.put(None)
        finally:
            if self.closed.is_set():
                self.share.stop()

    def _copy(self) -> None:
        self.window.clipboard_clear()
        self.window.clipboard_append(self.share.url)

    def _poll(self) -> None:
        if self.closed.is_set():
            return
        if self.deadline and time.monotonic() >= self.deadline:
            self.close()
            return
        # Arm expiry before touching the QR image or status widgets. A failed
        # refresh must not leave the server running indefinitely.
        try:
            self.timer_owner = self.window
            self.timer = self.window.after(500, self._poll)
        except (tk.TclError, RuntimeError):
            try:
                self.timer_owner = self.app
                self.timer = self.app.after(500, self._poll)
            except (tk.TclError, RuntimeError):
                self.close()
                return
        try:
            image = self.result.get_nowait()
        except queue.Empty:
            pass
        else:
            if image is None:
                self.note.configure(text=_("Could not start web access"))
                if hasattr(self.app, "live_phone_btn"):
                    self.app.live_phone_btn.configure(text=_("Could not start web access"))
                self.network.configure(state="readonly")
            else:
                self._display(image)
        button = getattr(self.app, "live_phone_btn", None)
        if button is not None and self.started:
            button.configure(text=_("Phones reading: {count}", count=self.share.readers()))
        if self.share.connected.is_set():
            if self.hinted:
                self.hint.pack_forget()
                self.hinted = False
        elif self.started and not self.hinted and time.monotonic() - self.started >= 20:
            self.hint.pack(padx=tokens.SPACE_MD, pady=tokens.SPACE_MD)
            self.hinted = True
            self.window.after_idle(self._fit_controls)

    def _display(self, image: str) -> None:
        self.note.configure(text=_sharing_note())
        if len(self.share.addresses) > 1:
            self.network.configure(values=self.share.addresses, state="readonly")
            self.network.set(urlsplit(self.share.url).hostname or "")
            self.network.pack(before=self.qr, pady=(0, tokens.SPACE_MD))
        self.started = time.monotonic()
        self.link.configure(state="normal")
        self.link.insert(0, self.share.url)
        self.link.configure(state="readonly")
        self.copy.configure(state="normal")
        if image:
            self.photo = tk.PhotoImage(master=self.window, data=image)
            self.qr.configure(image=self.photo)
        self.window.after_idle(self._fit_controls)

    def resume(self) -> None:
        self.deadline = 0.
        self.share.resume()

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
            if hasattr(self.app, "live_phone_btn"):
                self.app.live_phone_btn.configure(text=_("Show on phones"))
                self.app.live_end_share.pack_forget()
            self.timer_owner.after_cancel(self.timer)
            self.window.destroy()
        except tk.TclError:
            pass
