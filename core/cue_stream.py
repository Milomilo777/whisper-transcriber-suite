"""Optional, bounded batches of accepted lines for the desktop draft."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .task import TranscriptionTask

_BATCH = 200


def _line(row: dict[str, Any]) -> tuple[float, float, str]:
    return float(row["start"]), float(row["end"]), str(row["text"])


class CueStream:
    """Copy no word data and never let a broken preview interrupt decoding."""

    def __init__(self, task: TranscriptionTask) -> None:
        self._send = getattr(task, "cue_cb", None)
        self._pending: list[tuple[float, float, str]] = []
        self._next = 0
        self._due = 0.0
        self._lock = threading.RLock()
        self._timer: threading.Timer | None = None

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _expire(self) -> None:
        with self._lock:
            # A cancelled timer may already be waiting for this lock.
            if self._timer is threading.current_thread():
                self.flush()

    def close(self) -> None:
        with self._lock:
            self.flush()
            self._send = None

    def _disable(self) -> None:
        self._send = None
        self._cancel_timer()
        self._pending.clear()
        logging.getLogger(__name__).warning("Unable to report draft lines")

    def replay(self, rows: list[dict[str, Any]]) -> None:
        with self._lock:
            if not self._send:
                return
            try:
                for start in range(0, len(rows), _BATCH):
                    self._send(start, [_line(r) for r in rows[start:start + _BATCH]])
                self._next = len(rows)
            except Exception:
                self._disable()

    def append(self, index: int, row: dict[str, Any]) -> None:
        with self._lock:
            if not self._send:
                return
            try:
                if index != self._next:
                    self.flush()
                self._pending.append(_line(row))
                self._next = index + 1
                delay = self._due - time.monotonic()
                if len(self._pending) >= _BATCH or delay <= 0:
                    self.flush()
                elif self._timer is None:
                    self._timer = threading.Timer(delay, self._expire)
                    self._timer.daemon = True
                    self._timer.start()
            except Exception:
                self._disable()

    def flush(self) -> None:
        with self._lock:
            self._cancel_timer()
            if self._pending and self._send:
                try:
                    batch, self._pending = self._pending, []
                    self._send(self._next - len(batch), batch)
                    self._due = time.monotonic() + 0.3
                except Exception:
                    self._disable()

    def restart(self, *, whole: bool = False) -> None:
        with self._lock:
            # CUDA and loop retries re-decode only the remaining audio. Their
            # prefix stays accepted, even when the new timestamps overlap it.
            self.flush()
            if self._send:
                try:
                    if whole:
                        self._next = 0
                    self._send(self._next, [])
                    self._due = 0.0
                except Exception:
                    self._disable()
