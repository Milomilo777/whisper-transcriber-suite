"""ModelDownloadDialog — modal Toplevel that drives ``ensure_model``."""
from __future__ import annotations

import errno
import logging
import re
import socket
import ssl
import sys
import threading
import time
import tkinter as tk
import urllib.error
from queue import Empty, Queue
from tkinter import messagebox, ttk
from typing import Any, Iterator

from app.dpi import place_over, px
from app.i18n import _
from app.offline_text import shown_error
from core import offline
from core import model_manager as mm
from core.config import load_config, save_config
from core.logging_setup import redact_urls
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
    "tls handshake",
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
    "work offline",
    "could not reach",
    "unreachable",
    "no download host is available",
    "connection refused",
    "connection reset",
    "connection aborted",
    "timed out",
    "connection timeout",
    "name or service not known",
    "getaddrinfo failed",
    "temporary failure in name resolution",
    "proxy error",
    "proxy authentication required",
    "blocked on this network",
    "http 403. tried:",
    "http 407. tried:",
    "[winerror 10013]",
    "[winerror 10050]",
    "[winerror 10053]",
    "[winerror 10054]",
    "[winerror 10060]",
    "[winerror 10061]",
    "remote end closed connection",
    "pinned checksum",
    "repeated download stalls",
    "stopped early",
    "network is unreachable",
    "host is unreachable",
)


def _iter_causes(exc: BaseException) -> Iterator[BaseException]:
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        cur = stack.pop()
        if id(cur) in seen:
            continue
        seen.add(id(cur))
        yield cur
        if cur.__cause__ is not None:
            stack.append(cur.__cause__)
        elif cur.__context__ is not None and not cur.__suppress_context__:
            stack.append(cur.__context__)
        if isinstance(cur, urllib.error.URLError) and isinstance(cur.reason, BaseException):
            stack.append(cur.reason)


def classify_model_download_error(exc_or_text: BaseException | str | None) -> str:
    """Classify a model download error into one of the ``ERROR_KIND_*`` strings.

    Pure (no Tk). Checks the exception cause chain first, then falls back to
    the error text (because ``ensure_model`` wraps some failures into a plain
    ``RuntimeError``).
    """
    if exc_or_text is None:
        return ERROR_KIND_UNKNOWN
    chain = list(_iter_causes(exc_or_text)) if isinstance(exc_or_text, BaseException) else []
    network_error = False
    for error in chain:
        if isinstance(error, InsufficientDiskSpace) or mm._is_disk_full(error):
            return ERROR_KIND_DISK_FULL
        if getattr(error, "winerror", None) in mm._FILE_IN_USE_WINERRORS:
            return ERROR_KIND_UNKNOWN
        if getattr(error, "winerror", None) == 10013:  # WSAEACCES
            return ERROR_KIND_NETWORK
        names = mm._class_names(error)
        if isinstance(error, ssl.SSLError) or "SSLError" in names:
            return ERROR_KIND_TLS
        if isinstance(error, ModelDestinationNotWritable) or (
            isinstance(error, OSError) and (mm._is_permission_error(error) or error.errno == errno.EROFS)
        ):
            # A connect error can wrap a POSIX socket-level EACCES.
            return ERROR_KIND_NETWORK if network_error else ERROR_KIND_NOT_WRITABLE
        if isinstance(error, urllib.error.HTTPError):
            network_error |= 400 <= error.code < 600
        elif isinstance(error, (offline.OfflineModeError, socket.gaierror, urllib.error.URLError)):
            network_error = True
        else:
            network_error |= bool(names & mm._NETWORK_ERROR_NAMES)

    lower = (" ".join(str(error) for error in chain) if chain else str(exc_or_text)).lower()
    if "a file in the model folder is in use" in lower:
        return ERROR_KIND_UNKNOWN
    if any(cue in lower for cue in _TLS_CUES):
        return ERROR_KIND_TLS
    if any(cue in lower for cue in _DISK_FULL_CUES):
        return ERROR_KIND_DISK_FULL
    if "permission denied. tried:" in lower:
        return ERROR_KIND_NETWORK
    if any(cue in lower for cue in _NOT_WRITABLE_CUES):
        return ERROR_KIND_NOT_WRITABLE
    if network_error or re.search(r"\bhttp [45]\d\d\. tried:", lower) or any(cue in lower for cue in _NETWORK_CUES):
        return ERROR_KIND_NETWORK
    return ERROR_KIND_UNKNOWN


def model_download_next_step(error_kind: str, detail: str = "") -> str:
    """One short plain-English sentence saying what to do for ``error_kind``. Pure (no Tk)."""
    if error_kind == ERROR_KIND_TLS:
        return _("Check your computer's clock or ask your network administrator about certificate errors.")
    if error_kind == ERROR_KIND_NETWORK:
        if re.search(r"\bHTTP (?:Error )?404\b", detail, re.I):
            return _("Try another model or download host, or update the app.")
        if re.search(r"\bHTTP (?:Error )?(429|503)\b", detail, re.I):
            return _("Wait a moment, then try the model download again.")
        if "pinned checksum" in detail.lower():
            return _("The download failed verification. Try another network or host.")
        return (_("Turn off Work offline if enabled, then check your connection or try another network.") + " "
                + _("You can also copy the complete model folder from another computer into your Model folder."))
    if error_kind == ERROR_KIND_DISK_FULL:
        return _("Free up disk space or choose another Model folder in Advanced settings.")
    if error_kind == ERROR_KIND_NOT_WRITABLE:
        return _("Choose a writable Model folder in Advanced settings.")
    return _("Wait a moment, then try the model download again.")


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
    def __init__(self, master: "tk.Tk | tk.Toplevel", *, sample: bool = False, draft: bool = False) -> None:
        self._draft = draft
        self._sample = sample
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
        self._retrying = False
        self._rates: list[tuple[float, int]] = []
        self.status_var.set(_("Connecting…"))
        self.cancel_event.clear()
        try:
            # Re-enable the button a previous Cancel disabled, or the user
            # cannot cancel the retry either.
            self.cancel_btn.configure(state="normal")
        except tk.TclError:
            pass
        from core import task_settings
        from core._threads import safe_thread
        cfg = getattr(getattr(self, "master", None), "app_config", None)
        self._selection = task_settings.model_selection(cfg) if isinstance(cfg, dict) else None
        try:
            safe_thread(self._worker, name="model-download-dialog")
        except (RuntimeError, OSError) as exc:
            # No background thread will deliver a terminal event to the modal.
            self.error = redact_urls(str(exc) or repr(exc))
            self.done = True
            self.events.put(("done", None))

    def _worker(self) -> None:
        def status(msg: str) -> None:
            self.events.put(("status", msg))

        host, http = "-", None

        def progress(payload: dict[str, Any]) -> None:
            nonlocal host, http
            if "failed_host" in payload:
                host, http = payload["failed_host"], payload["http_status"]
                return
            self.events.put(("progress", payload))

        def log_failure(kind: str, error: Exception) -> None:
            reason = "checksum" if "pinned checksum" in str(error) else kind
            logging.getLogger(__name__).warning(
                "Model download failed class=%s http=%s host=%s cause=%s", kind, http or "-", host, reason)

        try:
            from core import task_settings
            cfg = load_config()
            task_settings.require_model_selection(getattr(self, "_selection", None), cfg)
            if getattr(self, "_draft", False) is True:
                from core.live_draft import draft_config
                target = draft_config(cfg, "tiny")
                if target is None:
                    raise ValueError("Draft model unavailable")
                cfg = target
            elif getattr(self, "_sample", False) is True:
                from core import live_model, sample_clip
                target = live_model.live_model_config(cfg, sample_clip.SAMPLE_MODEL)
                if target is None:
                    raise ValueError("Sample model unavailable")
                cfg = target
            ensure_model(cfg, status, progress, self.cancel_event)
            if getattr(self, "_draft", False) is True:
                from core.live_draft import installed_model
                if not installed_model(cfg):
                    raise ValueError("Draft model incomplete")
            self.success = True
        except DownloadCancelled:
            self.success = False
        except ModelDestinationNotWritable as e:
            log_failure(ERROR_KIND_NOT_WRITABLE, e)
            self.not_writable_dir = e.directory
            self.not_writable_reason = getattr(e, "reason", "permission")
            self.success = False
        except Exception as e:  # noqa: BLE001
            # str(e) can be "" for an exception raised with no message
            # (e.g. raise ValueError()) -- fall back so `if self.error:`
            # below still shows a dialog instead of closing silently.
            self.error_kind = classify_model_download_error(e)
            log_failure(self.error_kind, e)
            if self.error_kind == ERROR_KIND_NOT_WRITABLE and isinstance(e, OSError) and e.filename:
                self.not_writable_dir = str(e.filename)
            else:
                self.error = redact_urls(shown_error(e) or repr(e))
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

            if kind != "done" and self.cancel_event.is_set():
                continue
            if kind == "status":
                self.status_var.set(payload)
            elif kind == "progress":
                self._apply_progress(payload)
            elif kind == "done":
                if self.cancel_event.is_set():
                    # The model may already be installed. Cancel still withdraws
                    # the pending request to start transcription or retry setup.
                    self.success = False
                    self.destroy()
                    return
                if self.success:
                    self.destroy()
                    return
                if self.error or self.not_writable_dir is not None:
                    from core import stats

                    stats.post_download_failure(
                        getattr(getattr(self, "master", None), "app_config", {}), "model_download_error",
                        ERROR_KIND_NOT_WRITABLE if self.not_writable_dir is not None else self.error_kind,
                    )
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
                    next_step = model_download_next_step(self.error_kind, self.error)
                    messagebox.showerror(
                        _("Model setup failed"),
                        next_step,
                        detail=self.error,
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
                "Could not write to:\n{folder}\n\nPick a different folder now?",
                folder=directory,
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
        if "retrying" in payload:
            self._retrying = payload["retrying"]
        percent = payload.get("percent")
        if percent is not None:
            self.pb["value"] = percent

        if payload.get("status"):
            self.status_var.set(_("Connecting…") if payload.get("phase") == "download" and percent == 0
                                and not payload.get("downloaded")
                                else payload["status"])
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
            retained = payload.get("retained", 0)
            if downloaded >= total:
                self.status_var.set(_("Checking model…"))
            elif retained:
                self.status_var.set(_("Continuing download…"))
            elif not downloaded:
                self.status_var.set(_("Connecting…"))
            # Use recent byte deltas. The whole-attempt average includes the
            # initial connection and can be wildly misleading after a stall.
            samples = self._rates
            now = time.monotonic()
            if samples and (downloaded <= samples[-1][1] or now <= samples[-1][0]):
                samples.clear()
            samples.append((now, downloaded))
            del samples[:-6]
            rates = [(b - a) / (end - start) for (start, a), (end, b) in zip(samples, samples[1:])]
            remaining = None
            if (len(rates) >= 4 and now - samples[0][0] >= 4 and downloaded < total
                    and max(rates) <= 1.5 * min(rates)):
                import math
                speed = (downloaded - samples[0][1]) / (now - samples[0][0])
                remaining = math.ceil((total - downloaded) / speed)
        if getattr(self, "_retrying", False) is True and (not total or downloaded != total):
            self.status_var.set(_("Slow connection or busy server. Still trying…"))
            remaining = None
        if self.cancel_event.is_set() is True:
            self.status_var.set(_("Cancelling download..."))
        if speed:
            self.speed_var.set(_("Speed: {size}/s", size=fmt_bytes(speed)))
        if "remaining" in payload:
            self.remaining_var.set(_("Remaining: {time}", time=fmt_duration(remaining)))
