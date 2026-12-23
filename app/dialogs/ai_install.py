"""AIInstallDialog: the one window that installs the offline AI (engine and model).

Opened by "Install AI model…" in Advanced and by the transcript viewer when the local AI is
not installed. Nothing is downloaded before the user has seen names, sizes and licences and
pressed Download. Cancel keeps the partial file, so the next Download continues it.
"""
from __future__ import annotations

import logging
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

from app.dialogs.model_download import (
    ERROR_KIND_NETWORK,
    ERROR_KIND_TLS,
    classify_model_download_error,
    fmt_bytes,
    model_download_next_step,
)
from app.dpi import place_over, px
from app.i18n import _
from app.theme import tokens
from app.widgets.grab import take_grab_over
from app.offline_text import refusal_text
from core import llm, offline
from core.config import LoadedConfig, update_config
from core.logging_setup import redact_urls
from core.verified_download import DownloadCancelled

logger = logging.getLogger(__name__)


def enable_local_ai(config: dict[str, Any]) -> None:
    """Switch the AI tools on with the local provider, in config.json and in ``config``."""
    changes: dict[str, Any] = {"ai_enabled": True, "llm_provider": "local"}
    own_model = str(config.get("ai_model_path") or "").strip()
    if own_model and not llm.is_model_present(Path(own_model)):
        changes["ai_model_path"] = ""  # that file is gone; use the installed model
    update_config(lambda saved: saved.update(changes))
    config.update(changes)
    if isinstance(config, LoadedConfig) and config._config_baseline is not None:
        config._config_baseline.update(changes)


def _plan_or_reason() -> tuple[llm.LocalAIPlan | None, str]:
    """The install plan, or None and why this computer cannot run the offline AI."""
    try:
        return llm.local_ai_plan(), ""
    except llm.LocalAIUnsupported as e:
        logger.info("Offline AI not offered: %s", e)
        if e.min_ram_gb:
            return None, _("The offline AI needs a computer with at least {size} GB of memory.",
                           size=e.min_ram_gb)
        return None, _("The offline AI does not run on this system. It needs Windows, Linux on an "
                       "Intel or AMD processor, or macOS 13.3 or newer.")


def _error_text(error: BaseException) -> str:
    if offline.is_refusal(error):
        return refusal_text()
    kind = classify_model_download_error(error)
    detail = redact_urls(str(error) or repr(error))
    if kind in (ERROR_KIND_NETWORK, ERROR_KIND_TLS):
        return model_download_next_step(kind) + "\n\n" + detail
    return detail


class AIInstallDialog(tk.Toplevel):
    """``app`` is the main window (its ``app_config`` is switched on afterwards); ``on_ready``
    runs on the Tk thread once the offline AI can be used."""

    def __init__(self, master: tk.Misc, app: Any, on_ready: Callable[[], None] | None = None) -> None:
        # A child of the root, not of ``master``: a closed viewer or settings window would
        # take this window with it, and a finished download would never switch the AI on.
        super().__init__(master.nametowidget("."))
        self.title(_("Install AI model…"))
        self.resizable(False, False)
        self.transient(master)  # type: ignore[call-overload]
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._app = app
        self._on_ready = on_ready
        self._cancel_event = threading.Event()
        # Written by the worker thread, read by _poll on the Tk thread.
        self._progress: tuple[int, int] | None = None
        self._result: BaseException | bool | None = None
        self._running = False

        body = ttk.Frame(self, padding=18)
        body.pack(fill="both", expand=True)
        self._plan, reason = _plan_or_reason()
        if self._plan is not None:
            ttk.Label(body, wraplength=px(420), justify="left", text=_(
                "The AI tools run on this computer: your transcript is not sent anywhere. "
                "They work best in English. Answers can be wrong, so check them.")).pack(anchor="w")
            for line in self._file_lines(self._plan):
                ttk.Label(body, text=line).pack(anchor="w", pady=(8, 0))
        self._status = tk.StringVar(value=reason)
        self._bar = ttk.Progressbar(body, length=px(420), maximum=100)
        ttk.Label(body, textvariable=self._status, wraplength=px(420), justify="left",
                  foreground=tokens.themed(tokens.TEXT_MUTED)).pack(anchor="w", pady=(10, 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(14, 0))
        self._row = row
        self._close_btn = ttk.Button(row, text=_("Cancel") if self._plan else _("Close"), command=self._close)
        self._close_btn.pack(side="right")
        self._download_btn = ttk.Button(row, text=_("Download"), command=self._start)
        if self._plan is not None:
            if self._plan.size:
                self._download_btn.pack(side="right", padx=(0, 8))
                self._status.set(_("Total: {size}", size=fmt_bytes(self._plan.size)))
            else:
                self.after_idle(self._start)  # nothing to download: only check the files
        place_over(self, master)
        take_grab_over(master, self)

    @staticmethod
    def _file_lines(plan: llm.LocalAIPlan) -> list[str]:
        """One line per file, all names and numbers: the same in every language."""
        lines = [f"{plan.model.label}  ·  {fmt_bytes(plan.model.size)}  ·  {plan.model.licence}"]
        if plan.engine is not None:
            lines.append(f"llama.cpp  ·  {fmt_bytes(plan.engine.size)}  ·  MIT")
        return lines

    def _start(self) -> None:
        if self._running or self._plan is None:
            return
        plan = self._plan
        if plan.size and offline.is_offline():
            self._status.set(_("Not downloaded yet, and Work offline is on: turn it off to download this model."))
            return
        from app.dialogs.advanced import _start_model_job

        self._cancel_event.clear()
        self._progress = self._result = None
        self._running = True
        self._download_btn.state(["disabled"])
        self._status.set(_("Downloading…") if plan.size else _("Checking this computer…"))
        self._bar.pack(fill="x", pady=(10, 0), before=self._row)
        try:
            _start_model_job(lambda: self._work(plan), "llm-model-download")
        except (RuntimeError, OSError) as e:  # no thread: nothing else will deliver a result
            self._result = e
        self._poll()

    def _work(self, plan: llm.LocalAIPlan) -> None:
        def progress(done: int, total: int) -> None:
            self._progress = (done, total)

        try:
            llm.install_local_ai(plan, progress_cb=progress, cancel_event=self._cancel_event)
            self._result = True
        except Exception as e:  # noqa: BLE001 - shown by _finish on the Tk thread
            self._result = e

    def _poll(self) -> None:
        if self._result is not None:
            self._finish(self._result)
            return
        if self._progress is not None and not self._cancel_event.is_set():
            done, total = self._progress
            self._bar.configure(value=100 * done / max(total, 1))
            self._status.set(_("Total: {done} / {total}", done=fmt_bytes(done), total=fmt_bytes(total)))
        self.after(200, self._poll)

    def _finish(self, result: BaseException | bool) -> None:
        self._running = False
        if self._cancel_event.is_set() and result is not True:
            self.destroy()
            return
        self._bar.pack_forget()
        if isinstance(result, BaseException):
            if not isinstance(result, DownloadCancelled):
                logger.error("Installing the offline AI failed", exc_info=result)
            self._fail(_error_text(result))
            return
        try:
            enable_local_ai(self._app.app_config)
        except Exception as e:  # noqa: BLE001 - installed, but the switch could not be saved
            logger.exception("Could not switch the AI tools on")
            self._fail(str(e))
            return
        self._download_btn.pack_forget()
        self._status.set(_("The AI tools are ready."))
        self._close_btn.configure(text=_("Close"))
        self._close_btn.state(["!disabled"])
        if self._on_ready is not None:
            self._on_ready()

    def _fail(self, text: str) -> None:
        self._status.set(text)
        self._download_btn.configure(text=_("Try again"))
        self._download_btn.state(["!disabled"])
        if not self._download_btn.winfo_manager():
            self._download_btn.pack(side="right", padx=(0, 8))
        # What is already there now is not listed or counted again.
        self._plan = _plan_or_reason()[0] or self._plan

    def _close(self) -> None:
        if not self._running:
            self.destroy()
            return
        self._cancel_event.set()
        self._status.set(_("Cancelling…"))
        self._close_btn.state(["disabled"])


def offer_install(viewer: Any) -> None:
    """Open the window over the transcript viewer. Any thread; the viewer may be closing."""
    def show() -> None:
        if getattr(viewer, "_closing", False) or not viewer.winfo_exists():
            return
        from app.dialogs.transcript_viewer import refresh_ai_status

        AIInstallDialog(viewer, viewer.master, on_ready=lambda: refresh_ai_status(viewer.master))

    post = getattr(viewer, "_post_to_main", None)
    if callable(post):
        post(show)
