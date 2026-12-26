"""Separate crash copies for transcript edits. Never write to the original."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from threading import Event, Lock, Thread
from tkinter import messagebox
from typing import Any
from uuid import uuid4

from app.dialogs.viewer_exports import FileStamp, write_atomically
from app.i18n import _
from app.widgets.notice import notify
from core.paths import user_cache_dir
from core.process_exit import pid_alive

Draft = tuple[int, str]
Cues = list[dict[str, Any]]
Snapshot = tuple[Cues, Draft | None]


class Recovery:
    """Serialize immutable revisions in order, coalescing pending changes."""

    def __init__(self, source: str, stamp: FileStamp) -> None:
        key = os.fsencode(os.path.normcase(os.path.abspath(source))) + stamp[2]
        self.key = hashlib.sha256(key).hexdigest()
        self.folder = user_cache_dir() / "viewer-drafts"
        self.path = self.folder / f"{self.key}-{uuid4().hex}.draft"
        self.lock = Lock()
        self.idle = Event()
        self.idle.set()
        self.pending: tuple[Cues | None, Draft | None] | None = None
        self.failed = False
        self.previous: tuple[Path, bytes] | None = None
        self.accepted = False

    def read(self) -> Snapshot | None:
        for path in sorted(self.folder.glob(self.key + "-*.draft"),
                           key=lambda p: p.stat().st_mtime_ns, reverse=True):
            if path == self.path:
                continue
            try:
                raw = path.read_bytes()
                record = json.loads(raw)
                if not isinstance(record, dict) or record.get("source") != self.key:
                    continue
                pid = record.get("pid")
                if type(pid) is not int or pid_alive(pid):
                    continue
                cues = record.get("lines")
                if not isinstance(cues, list) or not cues or not all(isinstance(x, dict) for x in cues):
                    continue
                draft = record.get("typing")
                if draft is not None:
                    if not (isinstance(draft, list) and len(draft) == 2 and type(draft[0]) is int
                            and 0 <= draft[0] < len(cues) and isinstance(draft[1], str)):
                        continue
                    draft = (draft[0], draft[1])
                self.previous = path, hashlib.sha256(raw).digest()
                return cues, draft
            except (OSError, ValueError, RecursionError):
                continue
        return None

    def submit(self, cues: Cues | None, draft: Draft | None) -> None:
        with self.lock:
            self.pending = cues, draft
            if self.idle.is_set():
                self.idle.clear()
                Thread(target=self._flush, name="viewer-recovery", daemon=False).start()

    def _flush(self) -> None:
        while True:
            with self.lock:
                if self.pending is None:
                    self.idle.set()
                    return
                cues, draft = self.pending
                self.pending = None
            try:
                if cues is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    data = json.dumps({"source": self.key, "pid": os.getpid(), "lines": cues, "typing": draft})
                    write_atomically(str(self.path), data.encode("ascii"))
                # Retire only the exact crash copy accepted here, after its replacement is safe.
                if self.accepted and self.previous:
                    previous, digest = self.previous
                    self.previous = None
                    if previous.exists() and hashlib.sha256(previous.read_bytes()).digest() == digest:
                        previous.unlink(missing_ok=True)
                self.failed = False
            except Exception:
                logging.getLogger(__name__).warning("Could not update recovery copy", exc_info=True)
                self.failed = True


class Watch:
    """Offer an exact-match draft once. Never replace work begun during the read."""

    def __init__(self, viewer: Any) -> None:
        self.viewer = viewer
        self.store = Recovery(viewer.json_path, viewer._disk_stamp)
        self.original = viewer.segments
        self.last: tuple[Cues | None, Draft | None] = (None, None)
        self.found: Snapshot | None = None
        self.ready = Event()
        self.warned = False
        self.timer = viewer.after(200, self.tick)
        Thread(target=self._read, name="find-viewer-draft", daemon=True).start()

    def _read(self) -> None:
        try:
            self.found = self.store.read()
        except OSError:
            pass
        finally:
            self.ready.set()

    def tick(self) -> None:
        v = self.viewer
        if v._closing:
            return
        self.timer = v.after(2000, self.tick)
        ear = v._ear
        if self.ready.is_set() and self.found:
            lines, typing = self.found
            self.found = None
            if v.segments is self.original and not ear and not v._cue_drafts and messagebox.askyesno(
                _("Unsaved transcript edits"), _("Recover the unsaved corrections?"), parent=v,
            ) and v.segments is self.original and not v._cue_drafts and not v._closing:
                self.store.accepted = True
                v._apply_edit(lines, _("Recover corrections"))
                if typing:
                    v._correct_by_ear(typing[0], typing[1])
                ear = v._ear
        draft = ear.draft() if ear else None
        cues = v.segments if v._dirty or draft else None
        if self.store.failed and not self.warned:
            self.warned = True
            notify(v, _("Could not update the recovery copy. Save your changes."), "warning")
        if cues is not self.last[0] or draft != self.last[1] or self.store.failed:
            self.last = cues, draft
            self.store.submit(cues, draft)

    def close(self) -> None:
        self.viewer.after_cancel(self.timer)
        if self.last[0] is not None:
            self.store.submit(None, None)
