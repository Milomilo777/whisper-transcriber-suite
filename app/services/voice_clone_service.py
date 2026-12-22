"""Worker plumbing for the Clone Your Voice / Text to Voice tab.

Mirrors ``app.services.live_service.LiveTranscriber``'s shape (one
worker subprocess per session, a blocking call per request answered via
a threading.Event slot, graceful-then-forceful shutdown) but talks to
``core.voice_clone_worker`` -- its own, independent worker script and
protocol. See that module's docstring for why this isn't folded into
the shared transcription worker the way the Live tab's chunk action was.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional

from app.i18n import _, ngettext
from core._proc import kill_process_tree, new_session_kwargs, python_command

logger = logging.getLogger(__name__)

#: A single generation call measured ~50-57x real-time on CPU in
#: pre-implementation testing; a few sentences can genuinely take the
#: better part of an hour. Generous on purpose -- the UI shows its own
#: estimate and lets the user cancel (which kills the process) rather
#: than this timeout firing first on a merely-slow machine.
GENERATE_TIMEOUT_S = 3600.0


class VoiceCloneWorkerError(RuntimeError):
    """The voice-clone worker could not be started, or died mid-session."""


class VoiceCloneWorker:
    """Owns one voice-clone worker subprocess for the tab's session."""

    #: How long stop() lets the worker exit by itself before killing it.
    STOP_GRACE_S = 5.0
    #: The worker prints a heartbeat every 5 s from its own thread, also while
    #: it downloads or loads the model. A native library stuck in its import
    #: (seen with a BLAS DLL on Windows) holds the interpreter lock and stops
    #: the heartbeat too: after this long without any output the request is
    #: given up instead of showing "Loading the speech model" forever.
    SILENCE_TIMEOUT_S = 300.0
    #: How often a waiting generate() checks the silence and the deadline.
    WAIT_POLL_S = 1.0
    SUSPEND_GAP_S = 5.0

    def __init__(
        self,
        entry_file: str,
        *,
        log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.entry_file = entry_file
        self._log = log
        self._process: Optional[subprocess.Popen[str]] = None
        self._stopping: Optional[subprocess.Popen[str]] = None
        self._reader: Optional[threading.Thread] = None
        self._dead = threading.Event()
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._last_seen = time.monotonic()  # last line read from the worker

    # ---------- lifecycle -------------------------------------------

    def start(self) -> None:
        if self._process is not None:
            raise RuntimeError("VoiceCloneWorker already started")
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--voice-clone-worker"]
        else:
            cmd = [*python_command(), "-u", "-m", "core.voice_clone_worker"]
        kwargs: dict[str, Any] = {
            "cwd": os.path.dirname(os.path.abspath(self.entry_file)),
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        kwargs.update(new_session_kwargs())
        try:
            self._process = subprocess.Popen(cmd, **kwargs)
        except OSError as e:
            raise VoiceCloneWorkerError(f"Could not start the voice-clone worker: {e}") from e
        self._last_seen = time.monotonic()
        self._reader = threading.Thread(
            target=self._read_loop, name="voiceclone-worker-reader", daemon=True
        )
        self._reader.start()

    def _begin_stop(self) -> subprocess.Popen[str] | None:
        with self._lock:
            proc = self._process
            if proc is not None:
                # Keep the handle until a replacement can confirm that it exited.
                self._stopping = proc
                self._process = None
                self._dead.set()
            return proc

    def stop(self) -> None:
        proc = self._begin_stop()
        if proc is None:
            return
        self._fail_all_pending("Voice-clone session stopped.")
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write(json.dumps({"action": "shutdown"}) + "\n")
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=self.STOP_GRACE_S)
            return
        except subprocess.TimeoutExpired:
            logger.info("Voice-clone worker ignored shutdown; terminating tree")
        self._kill_process_tree(proc)

    def wait_for_exit(self, timeout: float = 15.0) -> bool:
        """Block until this worker's process (running or being stopped) has
        exited; past ``timeout`` kill its tree and wait briefly once more.

        Call before starting a replacement worker so two models are never
        loaded side by side. Returns True once no process of this worker is
        alive. Blocking: never call it on the Tk thread.
        """
        proc = self._process or self._stopping
        if proc is None:
            return True
        try:
            proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            logger.warning("Voice-clone worker %s still alive after %.0fs; killing it",
                           proc.pid, timeout)
        self._kill_process_tree(proc)
        return proc.poll() is not None

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
        # A generation in flight has no cooperative cancel (see
        # core.voice_clone_worker's docstring) -- killing the tree is
        # how the caller gives up on a run that's taking too long.
        kill_process_tree(proc, force=False)
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc, force=True)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass  # wait_for_exit still has the handle and can retry the kill

    def _abandon_worker(self, reason: str, *, log_reason: str = "") -> None:
        """Make the session terminal after a request is given up on.

        A timed-out generation cannot be cancelled cooperatively, and
        the worker only reads its next command after the current one
        finishes -- leaving it running would make every later request
        queue behind the abandoned generation (blocking the caller for
        up to another full timeout, with nothing to show for it). Kill
        the tree here exactly as the user-cancel path does, and mark the
        session dead so a retry fails fast instead of appearing to hang.
        """
        proc = self._begin_stop()
        self._dead.set()
        self._fail_all_pending(reason)
        if proc is None:
            return
        logger.info("Voice-clone worker abandoned (%s); terminating tree", log_reason or reason)
        self._kill_process_tree(proc)

    def is_running(self) -> bool:
        proc = self._process
        return proc is not None and not self._dead.is_set() and proc.poll() is None

    # ---------- the call the tab makes --------------------------------

    def generate(
        self,
        text: str,
        reference_paths: list[str],
        output_path: str,
        *,
        consent_accepted: bool,
        device: str = "cpu",
        on_model_loading: Optional[Callable[[], None]] = None,
        on_model_ready: Optional[Callable[[], None]] = None,
        instruct: str = "",
        language: str = "",
        speed: float = 1.0,
        timeout_s: float = GENERATE_TIMEOUT_S,
        consent_record: bool = True,
        reference_hashes: tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Send one generation request and block until it answers.

        Runs on the tab's own worker thread (never the Tk thread — a
        single call can take the better part of an hour on CPU, see
        GENERATE_TIMEOUT_S). Raises on worker death or timeout.
        """
        proc = self._process
        if proc is None or proc.poll() is not None or self._dead.is_set():
            raise VoiceCloneWorkerError("The voice-clone worker is not running.")
        req_id = uuid.uuid4().hex
        done = threading.Event()
        slot: dict[str, Any] = {
            "event": done, "result": None, "error": None,
            "on_model_loading": on_model_loading,
            "on_model_ready": on_model_ready,
        }
        with self._lock:
            self._pending[req_id] = slot
        payload = {
            "action": "generate",
            "id": req_id,
            "text": text,
            "reference_paths": reference_paths,
            "output_path": output_path,
            "consent_accepted": consent_accepted,
            "device": device,
            "instruct": instruct,
            "language": language,
            "speed": speed,
            "consent_record": consent_record,
            "reference_hashes": reference_hashes,
        }
        try:
            if proc.stdin is None:
                raise ValueError("voice-clone worker process has no stdin pipe")
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as e:
            with self._lock:
                self._pending.pop(req_id, None)
            raise VoiceCloneWorkerError(f"Voice-clone worker write failed: {e}") from e

        sent = time.monotonic()
        deadline = sent + max(GENERATE_TIMEOUT_S, timeout_s)
        last_poll = last_activity = sent
        while not done.wait(timeout=self.WAIT_POLL_S):
            if self._dead.is_set():
                # The session died (stop() or a worker exit) after this
                # call's entry check and before its slot was answered -- no
                # reader will ever answer it now. Fail at once instead of
                # blocking for the whole silence window.
                with self._lock:
                    self._pending.pop(req_id, None)
                raise VoiceCloneWorkerError("The voice-clone worker is not running.")
            now = time.monotonic()
            # A long gap in our own polling (for example system sleep)
            # says nothing about synthesis time or worker responsiveness.
            gap = now - last_poll
            if gap > self.SUSPEND_GAP_S:
                deadline += gap
                last_activity += gap
            last_poll = now
            last_activity = max(last_activity, self._last_seen)
            # The reason is shown to the person (interface language); the log says why in
            # English.
            if now >= deadline:
                log_reason = "no answer in time"
                reason = _("The voice-clone worker did not answer in time.")
            elif now - last_activity >= self.SILENCE_TIMEOUT_S:
                minutes = max(1, round(self.SILENCE_TIMEOUT_S / 60))
                log_reason = f"no sign of life for {minutes} min"
                reason = ngettext(
                    "The voice engine stopped responding (no sign of life for {n} minute) and "
                    "was stopped. Click Generate to try again; if it happens again, restart "
                    "the app.",
                    "The voice engine stopped responding (no sign of life for {n} minutes) and "
                    "was stopped. Click Generate to try again; if it happens again, restart "
                    "the app.",
                    minutes,
                )
            else:
                continue
            self._abandon_worker(reason, log_reason=log_reason)
            raise VoiceCloneWorkerError(reason)
        if slot["error"]:
            raise VoiceCloneWorkerError(str(slot["error"]))
        return slot["result"] or {}

    # ---------- reader ------------------------------------------------

    def _read_loop(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                self._last_seen = time.monotonic()
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except (ValueError, TypeError, RecursionError):
                    # RecursionError: a deeply nested line; the live and
                    # transcription readers treat it as a log line too.
                    self._log_line(line)
                    continue
                if not isinstance(msg, dict):
                    # A stray non-object line (a bare number or list from
                    # some library's own stdout print) parses as valid
                    # JSON but is not an event; _handle assumes a dict.
                    self._log_line(line)
                    continue
                try:
                    self._handle(msg)
                except Exception:  # noqa: BLE001
                    # This is the session's only reader: letting one bad
                    # event kill it would strand every later request for
                    # the full timeout. Report it and keep reading.
                    logger.exception("Unhandled voice-clone worker event: %s", line)
        except (OSError, ValueError):
            pass
        finally:
            self._dead.set()
            self._fail_all_pending("The voice-clone worker exited unexpectedly.")

    def _log_line(self, line: str) -> None:
        if self._log:
            try:
                self._log(f"[voice-clone worker] {line}")
            except Exception:  # noqa: BLE001
                # Called from the reader for malformed/non-object lines,
                # outside the per-event guard: a throwing log callback
                # must not take the session's only reader down.
                logger.exception("voice-clone log callback failed")

    def _handle(self, msg: dict[str, Any]) -> None:
        event = str(msg.get("event") or "")
        if event in ("ready", "heartbeat"):
            return
        if event == "log":
            if self._log:
                self._log(str(msg.get("message") or ""))
            return
        if event in ("model_loading", "model_ready"):
            # Broadcast to every pending request -- there is at most one
            # in flight in practice (the tab serialises generate calls),
            # but this stays correct even if that ever changes.
            with self._lock:
                slots = list(self._pending.values())
            for slot in slots:
                cb = slot.get(f"on_{event}")
                if cb:
                    try:
                        cb()
                    except Exception:  # noqa: BLE001
                        logger.exception("on_%s callback failed", event)
            return
        if event == "started":
            return
        if event in ("done", "error"):
            req_id = str(msg.get("id") or "")
            # Parse the payload BEFORE popping the slot: if a malformed
            # event is popped first and parsing then raises, the slot is
            # gone and its waiter blocks for the whole GENERATE_TIMEOUT_S
            # with nothing left that could ever wake it.
            result: Optional[dict[str, Any]] = None
            error: Optional[str] = None
            if event == "error":
                error = str(msg.get("message") or "Unknown voice-clone error")
            else:
                try:
                    result = {
                        "output_path": str(msg.get("output_path") or ""),
                        "audio_seconds": float(msg.get("audio_seconds") or 0.0),
                        "elapsed_seconds": float(msg.get("elapsed_seconds") or 0.0),
                        "warning": str(msg.get("warning") or ""),
                    }
                except (TypeError, ValueError):
                    error = "Malformed completion event from the voice-clone worker."
            with self._lock:
                slot = self._pending.pop(req_id, None)
            if slot is None:
                return
            if result is not None:
                slot["result"] = result
            else:
                slot["error"] = error or "Unknown voice-clone error"
            slot["event"].set()
            return
        if event == "model_error":
            # The worker emits this on its own when its voice runtime cannot
            # initialise (a broken SciPy DLL on Windows) and then exits: the
            # "exited unexpectedly" line alone hid the real, actionable
            # cause. Say what the worker reported (a throwing log callback
            # must not take the session's only reader down).
            self._log_line(str(msg.get("message") or "model error"))
            return

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
            pending = list(self._pending.items())
            self._pending.clear()
        for _req_id, slot in pending:
            slot["error"] = reason
            slot["event"].set()
