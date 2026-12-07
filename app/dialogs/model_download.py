"""ModelDownloadDialog — modal Toplevel that drives ``ensure_model``."""
from __future__ import annotations

import errno
import socket
import ssl
import sys
import threading
import time
import tkinter as tk
import urllib.error
from queue import Empty, Queue
from tkinter import messagebox, ttk
from typing import Any

from app.dpi import place_over, px
from app.i18n import _
from core import offline
from core.config import load_config, save_config
from core.model_manager import (
    DownloadCancelled,
    InsufficientDiskSpace,
    ModelDestinationNotWritable,
    ensure_model,
)

ERROR_KIND_TLS = "tls"
ERROR_KIND_NETWORK = "network"
ERROR_KIND_DISK_FULL = "disk_full"
ERROR_KIND_NOT_WRITABLE = "not_writable"
ERROR_KIND_UNKNOWN = "unknown"

_DISK_FULL_WINERRORS = {39, 112}
_FILE_IN_USE_WINERRORS = {32, 33}

_TLS_CUES = (
    "certificate_verify_failed",
    "certificate verify failed",
    "unable to get local issuer certificate",
    "self-signed certificate",
    "self signed certificate",
    "certificate has expired",
    "hostname mismatch",
    "ssl:",
    "sslerror",
    "ssl error",
    "tls ",
    "tls:",
)
_DISK_FULL_CUES = (
    "not enough free disk space",
    "no space left on device",
    "disk full",
    "insufficient disk space",
    "enospc",
)
_NOT_WRITABLE_CUES = (
    "not writable",
    "cannot write to the model folder",
    "permission denied",
    "access is denied",
    "read-only file system",
    "model folder is not available",
)
_NETWORK_CUES = (
    "offline",
    "could not reach",
    "unreachable",
    "no download host is available",
    "connection refused",
    "connection reset",
    "connection aborted",
    "timed out",
    "timeout",
    "name or service not known",
    "getaddrinfo failed",
    "temporary failure in name resolution",
    "proxy",
    "blocked on this network",
    "repeated download stalls",
    "stopped early",
    "network is unreachable",
    "host is unreachable",
)


def _iter_causes(exc: BaseException) -> list[BaseException]:
    seen: set[int] = set()
    chain: list[BaseException] = []
    stack: list[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        chain.append(cur)
        if isinstance(cur, urllib.error.URLError) and isinstance(cur.reason, BaseException):
            stack.append(cur.reason)
        if cur.__cause__ is not None:
            stack.append(cur.__cause__)
        if cur.__context__ is not None:
            stack.append(cur.__context__)
    return chain


def classify_model_download_error(exc_or_text: BaseException | str | None) -> str:
    """Classify a model download error into one of the ``ERROR_KIND_*`` strings.

    Pure (no Tk). Checks the exception cause chain first, then falls back to
    the error text (because ``ensure_model`` wraps some failures into a plain
    ``RuntimeError``).
    """
    if exc_or_text is None:
        return ERROR_KIND_UNKNOWN
    if isinstance(exc_or_text, BaseException):
        chain = _iter_causes(exc_or_text)
        text = " ".join(str(item) for item in chain if str(item))
        lower_chain = text.lower()
        for item in chain:
            if isinstance(item, ssl.SSLError):
                return ERROR_KIND_TLS
        if any(cue in lower_chain for cue in _TLS_CUES):
            return ERROR_KIND_TLS
        for item in chain:
            if isinstance(item, InsufficientDiskSpace):
                return ERROR_KIND_DISK_FULL
            if isinstance(item, OSError) and (
                item.errno == errno.ENOSPC
                or getattr(item, "winerror", None) in _DISK_FULL_WINERRORS
            ):
                return ERROR_KIND_DISK_FULL
        not_writable_errnos: set[int] = {errno.EACCES, errno.EPERM}
        rofs = getattr(errno, "EROFS", None)
        if isinstance(rofs, int):
            not_writable_errnos.add(rofs)
        for item in chain:
            if isinstance(item, ModelDestinationNotWritable):
                return ERROR_KIND_NOT_WRITABLE
            if isinstance(item, OSError) and getattr(item, "winerror", None) not in _FILE_IN_USE_WINERRORS:
                if isinstance(item, PermissionError) or item.errno in not_writable_errnos:
                    return ERROR_KIND_NOT_WRITABLE
        for item in chain:
            if isinstance(
                item,
                (offline.OfflineModeError, socket.gaierror, ConnectionError, TimeoutError, urllib.error.URLError),
            ):
                return ERROR_KIND_NETWORK
    else:
        text = str(exc_or_text)

    lower = text.lower()
    if not lower.strip():
        return ERROR_KIND_UNKNOWN
    if any(cue in lower for cue in _TLS_CUES):
        return ERROR_KIND_TLS
    if any(cue in lower for cue in _DISK_FULL_CUES):
        return ERROR_KIND_DISK_FULL
    if any(cue in lower for cue in _NOT_WRITABLE_CUES):
        return ERROR_KIND_NOT_WRITABLE
    if any(cue in lower for cue in _NETWORK_CUES):
        return ERROR_KIND_NETWORK
    return ERROR_KIND_UNKNOWN


def model_download_next_step(error_kind: str) -> str:
    """One short plain-English sentence saying what to do for ``error_kind``. Pure (no Tk)."""
    if error_kind == ERROR_KIND_TLS:
        return _(
            "Check your system date and time, or ask your network administrator "
            "to allow secure connections to huggingface.co."
        )
    if error_kind == ERROR_KIND_NETWORK:
        return _(
            "Check your internet connection, VPN, or proxy settings (and turn off "
            "Work offline if it is on), then try again."
        )
    if error_kind == ERROR_KIND_DISK_FULL:
        return _(
            "Free up space on this drive or choose a different folder in "
            "Advanced settings > Model folder, then try again."
        )
    if error_kind == ERROR_KIND_NOT_WRITABLE:
        return _(
            "Choose a folder you can write to in Advanced settings > Model folder, "
            "then try again."
        )
    return _("Check your connection and available disk space, then try again.")


def fmt_bytes(value: float | int | None) -> str:
    v = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} {unit}"
        v /= 1024
    return f"{v:.1f} TB"


def fmt_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "--:--"
    s = max(0, int(seconds))
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    return f"{h:02}:{m:02}:{sec:02}" if h else f"{m:02}:{sec:02}"


class ModelDownloadDialog(tk.Toplevel):
    def __init__(self, master: "tk.Tk | tk.Toplevel") -> None:
        super().__init__(master)
        self.title(_("Preparing Whisper model"))
        self.resizable(False, False)
        self.transient(master)
        try:
            # X11 refuses a grab while the window is not yet viewable
            # ("grab failed: window not viewable"); the dialog still works
            # without it, so a refused grab must not abort the download.
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        self.events: Queue = Queue()
        self.cancel_event = threading.Event()
        self.done = False
        self.success = False
        self.error: str | None = None
        self.error_kind: str = ERROR_KIND_UNKNOWN
        # Set when the model destination is not writable (e.g. a hub
        # under Program Files for a non-admin user). Carries the
        # offending directory so the poll handler can offer a re-pick.
        self.not_writable_dir: str | None = None
        # "permission" or "missing" (the folder's drive is not there).
        self.not_writable_reason = "permission"
        self.started = time.time()

        self.status_var = tk.StringVar(value=_("Starting model setup..."))
        self.detail_var = tk.StringVar(value="")
        self.elapsed_var = tk.StringVar(value=_("Elapsed: {time}", time=fmt_duration(0)))
        self.remaining_var = tk.StringVar(value=_("Remaining: {time}", time=fmt_duration(None)))
        self.speed_var = tk.StringVar(value=_("Speed: --"))
        self.size_var = tk.StringVar(value=_("Total: unknown"))

        body = ttk.Frame(self, padding=18)
        body.grid(row=0, column=0, sticky="nsew")

        # "Segoe UI" doesn't exist on macOS; fall back to the platform's
        # default UI font there while keeping the Windows look unchanged.
        _title_font = ("TkDefaultFont", 11, "bold") if sys.platform == "darwin" else ("Segoe UI", 11, "bold")
        ttk.Label(body, text=_("Downloading required model"), font=_title_font).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(body, textvariable=self.status_var).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(10, 4)
        )

        self.pb = ttk.Progressbar(body, length=px(420), mode="determinate", maximum=100)
        self.pb.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))

        ttk.Label(body, textvariable=self.detail_var).grid(row=3, column=0, columnspan=2, sticky="w")
        ttk.Label(body, textvariable=self.elapsed_var).grid(row=4, column=0, sticky="w", pady=(10, 0))
        ttk.Label(body, textvariable=self.remaining_var).grid(row=4, column=1, sticky="e", pady=(10, 0))
        ttk.Label(body, textvariable=self.speed_var).grid(row=5, column=0, sticky="w")
        ttk.Label(body, textvariable=self.size_var).grid(row=5, column=1, sticky="e")

        self.cancel_btn = ttk.Button(body, text=_("Cancel"), command=self.cancel)
        self.cancel_btn.grid(row=6, column=1, sticky="e", pady=(14, 0))

        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)

        if sys.platform == "win32":
            place_over(self, master)
        else:
            self.update_idletasks()
            x = master.winfo_rootx() + (master.winfo_width() - self.winfo_width()) // 2
            y = master.winfo_rooty() + (master.winfo_height() - self.winfo_height()) // 2
            self.geometry(f"+{max(x, 0)}+{max(y, 0)}")

        self._start_worker()
        self.after(100, self._poll)

    def _start_worker(self) -> None:
        """(Re)launch the background download against the current config.

        Reset per-attempt state first so a retry after a re-pick starts
        clean. Reads the config fresh inside the thread so a hub-folder
        change persisted between attempts is picked up.
        """
        self.done = False
        self.success = False
        self.error = None
        self.error_kind = ERROR_KIND_UNKNOWN
        self.not_writable_dir = None
        self.not_writable_reason = "permission"
        # The elapsed time shown counts this attempt, not the time spent
        # before the user picked another folder.
        self.started = time.time()
        # A retry can be triggered right after the user hit Cancel (the
        # cancel raced the not-writable error out of ensure_model). Without
        # clearing the event, the retry worker sees a stale cancellation,
        # raises DownloadCancelled immediately, and the dialog closes having
        # silently done nothing.
        self.cancel_event.clear()
        try:
            # Re-enable the button a previous Cancel disabled, or the user
            # cannot cancel the retry either.
            self.cancel_btn.configure(state="normal")
        except tk.TclError:
            pass
        from core._threads import safe_thread
        safe_thread(self._worker, name="model-download-dialog")

    def _worker(self) -> None:
        def status(msg: str) -> None:
            self.events.put(("status", msg))

        def progress(payload: dict[str, Any]) -> None:
            self.events.put(("progress", payload))

        try:
            ensure_model(load_config(), status, progress, self.cancel_event)
            self.success = True
        except DownloadCancelled:
            self.success = False
        except ModelDestinationNotWritable as e:
            self.not_writable_dir = e.directory
            self.not_writable_reason = getattr(e, "reason", "permission")
            self.success = False
        except PermissionError as e:
            # Bare permission error from anywhere in the download path
            # that wasn't wrapped — treat it like a not-writable dest so
            # the user gets the actionable re-pick prompt, not the raw
            # OS string.
            self.not_writable_dir = getattr(e, "filename", None) or str(e)
            self.success = False
        except Exception as e:  # noqa: BLE001
            # str(e) can be "" for an exception raised with no message
            # (e.g. raise ValueError()) -- fall back so `if self.error:`
            # below still shows a dialog instead of closing silently.
            self.error = str(e) or repr(e) or "Unknown error"
            self.error_kind = classify_model_download_error(e)
            self.success = False
        finally:
            self.done = True
            self.events.put(("done", None))

    def cancel(self) -> None:
        self.cancel_event.set()
        self.status_var.set(_("Cancelling download..."))
        self.cancel_btn.configure(state="disabled")

    def _poll(self) -> None:
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except Empty:
                break

            if kind == "status":
                self.status_var.set(payload)
            elif kind == "progress":
                self._apply_progress(payload)
            elif kind == "done":
                if self.success:
                    self.destroy()
                    return
                if self.not_writable_dir is not None:
                    # Offer a writable folder instead of the raw OS error.
                    if self._handle_not_writable(self.not_writable_dir):
                        # User picked a new folder — retry the download.
                        self.status_var.set(_("Retrying with the new folder..."))
                        self._start_worker()
                        self.after(100, self._poll)
                        return
                    self.destroy()
                    return
                if self.error:
                    next_step = model_download_next_step(self.error_kind)
                    messagebox.showerror(
                        _("Model setup failed"),
                        f"{next_step}\n\n{self.error}",
                        parent=self,
                    )
                self.destroy()
                return

        elapsed = time.time() - self.started
        self.elapsed_var.set(_("Elapsed: {time}", time=fmt_duration(elapsed)))
        self.after(100, self._poll)

    def _handle_not_writable(self, directory: str) -> bool:
        """Offer the user a chance to pick a writable hub folder.

        Returns True when the user picked + persisted a new folder (so
        the caller should retry the download), False otherwise. Always
        shows a clear, actionable message — never the raw OS string.
        """
        if getattr(self, "not_writable_reason", "permission") == "missing":
            title = _("Model folder not available")
            body = _(
                "The model folder is not available:\n\n{folder}\n\n"
                "Its drive may be unplugged or disconnected. Reconnect it "
                "and try again, or choose a different folder.\n\n"
                "Pick a different folder now?", folder=directory,
            )
        else:
            title = _("Model folder not writable")
            body = _(
                "Whisper could not write to:\n\n{folder}\n\n"
                "It may need administrator rights, or you can choose a "
                "different folder under your user profile.\n\n"
                "Pick a different folder now?", folder=directory,
            )
        retry = messagebox.askyesno(title, body, parent=self)
        if not retry:
            return False

        # Open the hub picker on a fresh copy of the on-disk config so
        # the user's new choice is persisted to disk before we re-read
        # it in the retry worker.
        try:
            from app.dialogs.hub_setup import HubSetupDialog
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(
                _("Model setup failed"),
                _("Could not open the folder picker: {error}", error=e),
                parent=self,
            )
            return False

        cfg = load_config()
        picked: dict[str, str | None] = {"path": None}

        def _on_done(path: str) -> None:
            picked["path"] = path

        dlg = HubSetupDialog(self, cfg, save=save_config, on_done=_on_done)
        self.wait_window(dlg)

        # Only retry if the user actually committed a new folder (OK /
        # Use default). Cancel returns a session path but does not save,
        # so don't loop back into the same failing location blindly.
        if not dlg.saved:
            return False
        # The retry worker re-reads the config from disk, but the app's
        # long-lived copy kept the old (failing) folder until restart:
        # _model_bytes_present and the Live tab read it, so the next
        # transcription asked for the download again and a Live download
        # targeted the folder that just failed. Mirror the two keys the
        # picker committed (absent on hosts without an app config).
        app_cfg = getattr(self.master, "app_config", None)
        if isinstance(app_cfg, dict):
            app_cfg["hub_folder"] = cfg.get("hub_folder")
            app_cfg["model_path"] = cfg.get("model_path")
        return True

    def _apply_progress(self, payload: dict[str, Any]) -> None:
        percent = payload.get("percent")
        if percent is not None:
            self.pb["value"] = percent

        if payload.get("status"):
            self.status_var.set(payload["status"])
        if payload.get("detail"):
            self.detail_var.set(payload["detail"])

        total = payload.get("total")
        downloaded = payload.get("downloaded")
        speed = payload.get("speed")
        remaining = payload.get("remaining")

        if total:
            self.size_var.set(_("Total: {size}", size=fmt_bytes(total)))
        if downloaded is not None and total:
            self.size_var.set(_("Total: {done} / {total}", done=fmt_bytes(downloaded), total=fmt_bytes(total)))
        if speed:
            self.speed_var.set(_("Speed: {size}/s", size=fmt_bytes(speed)))
        if "remaining" in payload:
            self.remaining_var.set(_("Remaining: {time}", time=fmt_duration(remaining)))
