"""Separate crash copies for transcript edits. Never write to the original."""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
from threading import Event, Lock, Thread
import time
from tkinter import messagebox
from typing import Any
from uuid import uuid4

from app.dialogs.viewer_exports import FileStamp, file_stamp, write_atomically
from app.i18n import _
from app.widgets.notice import notify
from core.config import user_data_dir
from core.paths import publish_new_file
from core.process_exit import pid_alive

Draft = tuple[int, str]
Cues = list[dict[str, Any]]
Snapshot = tuple[Cues, Draft | None]
_KEEP_SECONDS = 28 * 86400


def _key(source: str, digest: bytes) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(source)) + digest).hexdigest()


def _regular(path: Path) -> os.stat_result:
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("Linked or non-regular viewer draft")
    return info


def _verified(path: Path, info: os.stat_result, digest: bytes) -> bytes | None:
    try:
        if os.path.samestat(info, _regular(path)):
            raw = path.read_bytes()
            if hashlib.sha256(raw).digest() == digest and os.path.samestat(info, _regular(path)):
                return raw
    except FileNotFoundError:
        return None
    except OSError:
        pass
    logging.getLogger(__name__).warning("Leaving a changed or inaccessible viewer draft in place")
    return None


def _retire(path: Path, info: os.stat_result, digest: bytes) -> None:
    """Check again under a private name in case another file arrived during the move."""
    if _verified(path, info, digest) is None:
        return
    held = path.with_name(f".viewer-{uuid4().hex}.hold")
    publish_new_file(path, held)
    removed = False
    try:
        if _verified(held, info, digest) is not None:
            held.unlink()
            removed = True
    finally:
        if not removed:
            # An exclusive restore leaves both copies intact on a second collision.
            publish_new_file(held, path)


class Recovery:
    """Serialize immutable revisions in order, coalescing pending changes."""

    def __init__(self, source: str, stamp: FileStamp, original: Cues | None = None) -> None:
        self.source = os.path.abspath(source)
        self.key = _key(self.source, stamp[2])
        self.original = original or []
        self.folder = user_data_dir() / "viewer-drafts"
        self.path = self.folder / f"{self.key}-{uuid4().hex}.draft"
        self._active: tuple[os.stat_result, bytes] | None = None
        self.lock = Lock()
        self.idle = Event()
        self.idle.set()
        self.pending: tuple[Cues | None, Draft | None] | None = None
        self.failed = False
        self.previous: tuple[Path, bytes] | None = None
        self._previous_info: os.stat_result | None = None
        self.accepted = False
        self.declined = False

    def prune(self) -> None:
        """On the reader thread, expire declined and obsolete copies only."""
        cutoff = time.time() - _KEEP_SECONDS
        for path in self.folder.glob("*"):
            if not re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{32}\.(draft|declined)", path.name):
                continue
            try:
                info = _regular(path)
                if info.st_mtime >= cutoff:
                    continue
                raw = path.read_bytes()
                record = json.loads(raw)
                if not isinstance(record, dict) or record.get("source") != path.name[:64]:
                    continue
                if path.suffix == ".draft":
                    pid, source = record.get("pid"), record.get("path")
                    if type(pid) is not int or pid_alive(pid) or not isinstance(source, str):
                        continue
                    try:
                        status = os.stat(source)
                    except FileNotFoundError:
                        # A missing drive or disconnected share is inconclusive.
                        if not Path(source).parent.is_dir():
                            continue
                    else:
                        if not stat.S_ISREG(status.st_mode):
                            continue
                        stamp = file_stamp(source)
                        if stamp is None or _key(source, stamp[2]) == record["source"]:
                            continue
                if _regular(path).st_mtime < cutoff:
                    _retire(path, info, hashlib.sha256(raw).digest())
            except (OSError, ValueError, RecursionError):
                continue

    def read(self) -> Snapshot | None:
        candidates: list[tuple[int, Path]] = []
        for path in self.folder.glob(self.key + "-*.draft"):
            if path == self.path:
                continue
            try:
                candidates.append((_regular(path).st_mtime_ns, path))
            except OSError:
                # Another viewer can retire its draft between listing and stat.
                continue
        for _, path in sorted(candidates, key=lambda item: item[0], reverse=True):
            try:
                info = _regular(path)
                raw = path.read_bytes()
                record = json.loads(raw)
                if not isinstance(record, dict) or record.get("source") != self.key:
                    continue
                pid = record.get("pid")
                if type(pid) is not int or pid_alive(pid):
                    continue
                lines = record.get("lines")
                if not isinstance(lines, list) or not lines or not all(
                    isinstance(x, dict) or (type(x) is int and 0 <= x < len(self.original)) for x in lines
                ):
                    continue
                cues = [self.original[x] if type(x) is int else x for x in lines]
                draft = record.get("typing")
                if draft is not None:
                    if not (isinstance(draft, list) and len(draft) == 2 and type(draft[0]) is int
                            and 0 <= draft[0] < len(cues) and isinstance(draft[1], str)):
                        continue
                    draft = (draft[0], draft[1])
                self.previous = path, hashlib.sha256(raw).digest()
                self._previous_info = info
                return cues, draft
            except (OSError, ValueError, RecursionError):
                continue
        return None

    def decline(self) -> None:
        self.declined = True
        self.submit(None, None)

    def submit(self, cues: Cues | None, draft: Draft | None) -> None:
        with self.lock:
            self.pending = cues, draft
            if self.idle.is_set():
                self.idle.clear()
                Thread(target=self._flush, name="viewer-recovery", daemon=False).start()

    def _publish(self, data: bytes, suffix: str) -> tuple[Path, os.stat_result, bytes]:
        # A fresh name keeps the old revision recoverable until the new one
        # has been opened and checked. Declined copies get a fresh clock too.
        path = self.folder / f"{self.key}-{uuid4().hex}.{suffix}"
        stamp = write_atomically(str(path), data, create_only=True)
        info = _regular(path)
        if _verified(path, info, stamp[2]) != data:
            raise OSError("Could not verify the new viewer draft")
        return path, info, stamp[2]

    def _flush(self) -> None:
        while True:
            with self.lock:
                if self.pending is None:
                    self.idle.set()
                    return
                cues, draft = self.pending
                self.pending = None
            try:
                old_path, active = self.path, self._active
                if cues is not None:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    # Immutable rows can still refer to their exact saved version
                    # after splits, joins and undo. Serialize only changed rows.
                    indices = {id(row): i for i, row in enumerate(self.original)}
                    lines = [indices.get(id(row), row) for row in cues]
                    data = json.dumps({"source": self.key, "path": self.source, "pid": os.getpid(),
                                       "lines": lines, "typing": draft})
                    self.path, info, digest = self._publish(data.encode("ascii"), "draft")
                    self._active = info, digest
                if active:
                    _retire(old_path, *active)
                    if cues is None:
                        self._active = None
                # Retire only the exact crash copy accepted here, after its replacement is safe.
                if (self.accepted or self.declined) and self.previous and self._previous_info:
                    previous, digest = self.previous
                    raw = _verified(previous, self._previous_info, digest)
                    if raw is not None:
                        if self.declined:
                            self._publish(raw, "declined")
                        _retire(previous, self._previous_info, digest)
                    self.previous = None
                    self._previous_info = None
                self.failed = False
            except Exception:
                logging.getLogger(__name__).warning("Could not update recovery copy", exc_info=True)
                self.failed = True


class Watch:
    """Offer an exact-match draft once. Never replace work begun during the read."""

    def __init__(self, viewer: Any) -> None:
        self.viewer = viewer
        self.store = Recovery(viewer.json_path, viewer._disk_stamp, viewer.segments)
        self.original = viewer.segments
        self.stamp = viewer._disk_stamp
        self.checking: str | None = None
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
        self.store.prune()

    def _unchanged(self) -> bool:
        v = self.viewer
        return (not v._closing and v.segments is self.original and v._disk_stamp == self.stamp
                and not v._ear and not v._cue_drafts)

    def _verify(self, snapshot: Snapshot, *, accepted: bool) -> None:
        """Check the transcript and the chosen draft off Tk on both sides of the prompt."""
        v = self.viewer
        done = Event()
        matches = False

        def read() -> None:
            nonlocal matches
            try:
                previous = self.store.previous
                info = self.store._previous_info
                if previous is not None and info is not None and file_stamp(self.store.source) == self.stamp:
                    path, digest = previous
                    matches = _verified(path, info, digest) is not None
            except OSError:
                # The draft may already have been recovered by another viewer.
                pass
            finally:
                done.set()

        def poll() -> None:
            self.checking = None
            if not self._unchanged():
                return
            if not done.is_set():
                self.checking = v.after(30, poll)
                return
            if not matches:
                return
            if accepted:
                lines, typing = snapshot
                self.store.accepted = True
                v._apply_edit(lines, _("Recover corrections"))
                if typing:
                    v._correct_by_ear(*typing)
                self._snapshot()
                return
            recover = messagebox.askyesno(
                _("Unsaved transcript edits"), _("Recover the unsaved corrections?"), parent=v,
            )
            if not self._unchanged():
                return
            if recover:
                self._verify(snapshot, accepted=True)
            else:
                self.store.decline()

        Thread(target=read, name="verify-viewer-draft", daemon=True).start()
        self.checking = v.after(30, poll)

    def tick(self) -> None:
        v = self.viewer
        if v._closing:
            return
        self.timer = v.after(2000, self.tick)
        if self.ready.is_set() and self.found:
            if self._unchanged():
                self._verify(self.found, accepted=False)
            self.found = None
        self._snapshot()

    def _snapshot(self) -> None:
        v = self.viewer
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
        if self.checking:
            self.viewer.after_cancel(self.checking)
            self.checking = None
        if self.last[0] is not None:
            self.store.submit(None, None)
