"""Optional, bounded batches of accepted lines for the desktop draft."""
from __future__ import annotations

import logging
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

    def _disable(self) -> None:
        self._send = None
        self._pending.clear()
        logging.getLogger(__name__).warning("Unable to report draft lines")

    def replay(self, rows: list[dict[str, Any]]) -> None:
        if not self._send:
            return
        try:
            for start in range(0, len(rows), _BATCH):
                self._send(start, [_line(r) for r in rows[start:start + _BATCH]])
            self._next = len(rows)
        except Exception:
            self._disable()

    def append(self, index: int, row: dict[str, Any]) -> None:
        if not self._send:
            return
        try:
            if index != self._next:
                self.flush()
            self._pending.append(_line(row))
            self._next = index + 1
            if len(self._pending) >= _BATCH or time.monotonic() >= self._due:
                self.flush()
        except Exception:
            self._disable()

    def flush(self) -> None:
        if self._pending and self._send:
            try:
                batch, self._pending = self._pending, []
                self._send(self._next - len(batch), batch)
                self._due = time.monotonic() + 0.3
            except Exception:
                self._disable()

    def restart(self, *, whole: bool = False) -> None:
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
