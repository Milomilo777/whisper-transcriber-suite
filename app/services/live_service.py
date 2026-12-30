"""Worker plumbing for the Live tab.

Live chunks need a loaded Whisper model. Loading one in the GUI process
is not an option here: ``app/`` deliberately never imports faster-whisper
(the model lives in ``core.worker`` subprocesses), and an in-process model
would put ~1.5-3 GB in the Tk process and freeze the UI during inference.

So a live session gets its **own** worker subprocess, spawned on Start and
shut down on Stop. It is deliberately separate from
``TranscriptionService``'s pool: sharing that pool would make a live
session and a queued file fight over the same worker, and whichever lost
would stall. The cost is a second model resident while a live session runs
alongside a transcription, which the tab says out loud rather than hiding.

The worker speaks the same newline-delimited JSON protocol as always; this
adds only the ``transcribe_live`` action (add-only, see ``core/worker.py``).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional

from core.language_prior import LANGUAGE_LOCK_MIN_PROB
from core._proc import kill_process_tree, new_session_kwargs, python_command

logger = logging.getLogger(__name__)

#: How long to wait for the model to load before giving up on Start.
MODEL_READY_TIMEOUT_S = 600.0
#: How long a single chunk may take before it is abandoned. Generous: a
#: large model on a weak CPU is slow, and abandoning early would silently
#: drop audio the user spoke.
CHUNK_TIMEOUT_S = 180.0


class LiveWorkerError(RuntimeError):
    """The live worker could not be started or died mid-session."""


class LiveTranscriber:
    """Owns one worker subprocess and turns chunk WAVs into text.

    ``transcribe_chunk`` is what :class:`core.live.LiveSession` calls; it
    blocks on the live consumer thread (never the Tk thread).
    """

    def __init__(
        self,
        entry_file: str,
        *,
        language: Optional[str] = None,
        log: Optional[Callable[[str], None]] = None,
        model_slug: Optional[str] = None,
        expected_main: Optional[str] = None,
        dictation: bool = False,
    ) -> None:
        self.entry_file = entry_file
        self.language = language
        #: Catalog slug for the worker to load instead of the main model.
        self.model_slug = model_slug
        self.expected_main = expected_main
        self._dictation = dictation
        #: Set when auto-detect locked onto a language this session.
        self.locked_language = ""
        self.device = ""
        self._log = log
        self._process: Optional[subprocess.Popen[str]] = None
        self._reader: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._dead = threading.Event()
        self._startup_error = ""
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._token = uuid.uuid4().hex

    # ---------- lifecycle -------------------------------------------

    def start(self, *, wait_ready: bool = True) -> None:
        if self._process is not None:
            raise RuntimeError("LiveTranscriber already started")
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--worker"]
        else:
            cmd = [*python_command(), "-u", "-m", "core.worker"]
        from core.hardware import transcription_worker_env

        env = transcription_worker_env()
        env["WHISPER_WORKER_TOKEN"] = self._token
        from core.live_model import DICTATION_ENV, LIVE_MAIN_ENV, LIVE_MODEL_ENV

        env.pop(DICTATION_ENV, None)
        if self._dictation:
            env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_IMPLICIT_TOKEN="1")
            env[DICTATION_ENV] = "1"

        env.pop(LIVE_MAIN_ENV, None)
        if self.model_slug:
            env[LIVE_MODEL_ENV] = self.model_slug
        else:
            env.pop(LIVE_MODEL_ENV, None)
        if self.expected_main:
            env[LIVE_MAIN_ENV] = self.expected_main
        kwargs: dict[str, Any] = {
            "cwd": os.path.dirname(os.path.abspath(self.entry_file)),
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        kwargs.update(new_session_kwargs())
        try:
            self._process = subprocess.Popen(cmd, **kwargs)
        except OSError as e:
            raise LiveWorkerError(f"Could not start the live worker: {e}") from e
        self._reader = threading.Thread(
            target=self._read_loop, name="live-worker-reader", daemon=True
        )
        self._reader.start()
        if wait_ready:
            self.wait_ready()

    def wait_ready(self, timeout: float = MODEL_READY_TIMEOUT_S) -> None:
        """Block until the worker's model is loaded. Raises on failure."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            ready = self._ready.wait(timeout=max(0.0, min(0.2, remaining)))
            if self._dead.is_set() or (ready and not self.is_running()):
                raise LiveWorkerError(
                    self._startup_error
                    or "The live worker exited while loading the model."
                )
            if ready:
                return
            if remaining <= 0:
                raise LiveWorkerError(
                    "Timed out waiting for the speech model to load. "
                    "Pick a faster model in the Live tab's Model list."
                )

    def stop(self) -> None:
        proc = self._process
        self._process = None
        if proc is None:
            return
        # Release anyone blocked on a chunk before tearing the pipe down.
        self._dead.set()
        self._fail_all_pending("Live session stopped.")
        try:
            if proc.stdin and not proc.stdin.closed:
                self._write(proc, {"action": "shutdown"})
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=5.0)
            return
        except subprocess.TimeoutExpired:
            logger.info("Live worker ignored shutdown; terminating tree")
        kill_process_tree(proc, force=False)
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc, force=True)

    def is_running(self) -> bool:
        proc = self._process
        return proc is not None and not self._dead.is_set() and proc.poll() is None

    def memory_mb(self) -> int:
        """Worker resident memory in MiB, or zero if unavailable."""
        proc = self._process
        if proc is None or proc.poll() is not None:
            return 0
        try:
            import psutil
            return int(psutil.Process(proc.pid).memory_info().rss // (1 << 20))
        except Exception:  # The worker may have exited since poll().
            return 0

    # ---------- the call core.live.LiveSession makes ------------------

    def transcribe_chunk(self, wav_path: str, *, defer_language: bool = False) -> dict[str, Any]:
        """Send one chunk and block until its text comes back.

        Runs on the live consumer thread. Raises on worker death or
        timeout; :class:`core.live.LiveSession` catches that, reports it,
        and keeps the session alive for the next chunk.
        """
        result = self._request({"file_path": wav_path})
        if not defer_language:
            self.accept_language(result)
        return result

    def transcribe_pcm(self, pcm: bytes) -> str:
        """Decode one key hold. Auto detection starts fresh on every press."""
        from core.live_model import MAX_DICTATION_BYTES

        if not self._dictation:
            raise LiveWorkerError("Start a dictation worker first.")
        if not pcm or len(pcm) % 2 or len(pcm) > MAX_DICTATION_BYTES:
            raise LiveWorkerError("Invalid dictation audio.")
        result = self._request({"pcm": base64.b64encode(pcm).decode("ascii")})
        return str(result["text"])

    def _request(self, source: dict[str, str]) -> dict[str, Any]:
        proc = self._process
        if proc is None or proc.poll() is not None:
            raise LiveWorkerError("The live worker is not running.")
        chunk_id = uuid.uuid4().hex
        done = threading.Event()
        slot: dict[str, Any] = {"event": done, "result": None, "error": None}
        with self._lock:
            self._pending[chunk_id] = slot
        if self._dead.is_set():
            # The worker died (or stop() tore the pipe down) between the
            # entry check and this registration: the reader thread has
            # already failed everything pending and will never answer
            # this id, so the wait below would burn the whole chunk
            # timeout for nothing.
            with self._lock:
                self._pending.pop(chunk_id, None)
            raise LiveWorkerError("The live worker is not running.")
        payload = {
            "action": "transcribe_live",
            "id": chunk_id,
            **source,
            "language": self.language or None,
        }
        try:
            self._write(proc, payload)
        except (OSError, ValueError) as e:
            with self._lock:
                self._pending.pop(chunk_id, None)
            raise LiveWorkerError(f"Live worker write failed: {e}") from e

        if not done.wait(timeout=CHUNK_TIMEOUT_S):
            with self._lock:
                self._pending.pop(chunk_id, None)
            raise LiveWorkerError(
                "The live worker did not answer in time; this machine may be "
                "too slow for the selected model."
            )
        if slot["error"]:
            raise LiveWorkerError(str(slot["error"]))
        return slot["result"] or {"text": "", "language": ""}

    def _write(self, proc: subprocess.Popen[str], payload: dict[str, Any]) -> None:
        if proc.stdin is None:
            raise ValueError("live worker process has no stdin pipe")
        # A full minute can fill the pipe before the response timeout starts.
        # Killing our own stalled reader also releases a concurrent stop().
        def unblock() -> None:
            try:
                proc.kill()
            except OSError:
                pass

        timer = threading.Timer(5.0, unblock) if self._dictation else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        finally:
            if timer:
                timer.cancel()

    def accept_language(self, result: dict[str, Any]) -> None:
        """After auto-detect is confident once, stop re-detecting per chunk."""
        if any(isinstance(row, dict) and row.get("suspect_reason") == "repetition"
               for row in result.get("segments") or []):
            if self._log:
                self._log("Hallucination detector flagged 1 segment(s) "
                          "as suspect — open the transcript viewer to review.")
            return
        if self.language:
            return
        lang = str(result.get("language") or "")
        prob = float(result.get("language_probability") or 0.0)
        if not lang or not str(result.get("text") or "").strip():
            return
        if not LANGUAGE_LOCK_MIN_PROB <= prob <= 1:
            return
        self.language = lang
        self.locked_language = lang
        if self._log:
            self._log(
                f"Live: detected language '{lang}' ({prob:.0%}); using it for "
                f"the rest of this session."
            )

    # ---------- reader ------------------------------------------------

    def _read_loop(self) -> None:
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except (ValueError, TypeError, RecursionError):
                    msg = None
                if not isinstance(msg, dict):
                    # The worker also emits plain text on stderr->stdout, and
                    # a stray print can be valid JSON that is not an object
                    # (a number, a list); either is a log line, not an event.
                    if self._log:
                        self._log(f"[live worker] {line}")
                    continue
                self._handle(msg)
        except (OSError, ValueError):
            pass
        finally:
            self._dead.set()
            self._fail_all_pending("The live worker exited unexpectedly.")

    def _handle(self, msg: dict[str, Any]) -> None:
        event = str(msg.get("event") or "")
        if event == "ready":
            self.device = str(msg.get("device") or "")
            self._ready.set()
            return
        if event == "startup_error":
            self._startup_error = str(msg.get("message") or "")
            self._dead.set()
            return
        if event == "log":
            if self._log:
                self._log(str(msg.get("message") or ""))
            return
        if event in ("live_result", "live_error"):
            chunk_id = str(msg.get("id") or "")
            with self._lock:
                slot = self._pending.pop(chunk_id, None)
            if slot is None:
                return
            if event == "live_error":
                slot["error"] = msg.get("message") or "Unknown live error"
            else:
                try:
                    prob = float(msg.get("language_probability") or 0.0)
                except (TypeError, ValueError):
                    prob = 0.0
                slot["result"] = {
                    "text": str(msg.get("text") or ""),
                    "language": str(msg.get("language") or ""),
                    "language_probability": prob,
                    "segments": msg.get("segments") or [],
                }
            slot["event"].set()

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
            pending = list(self._pending.items())
            self._pending.clear()
        for _chunk_id, slot in pending:
            slot["error"] = reason
            slot["event"].set()
