"""Separate crash copies for transcript edits. Never write to the original."""
from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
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

from app.dialogs.viewer_exports import FileStamp, file_stamp, transcript_locks, write_atomically
from app.i18n import _
from app.widgets.notice import notify
from core.config import user_data_dir
from core.paths import publish_new_file
from core.process_exit import pid_alive
from core.writers.base import MAX_SECONDS

Draft = tuple[int, str]
Cues = list[dict[str, Any]]
Snapshot = tuple[Cues, Draft | None]
_KEEP_SECONDS = 28 * 86400

_CueKey = tuple[int, int, str, str]


def _cue_key(row: dict[str, Any]) -> _CueKey:
    start, end = row["start"], row["end"]
    if (type(start) not in (int, float) or type(end) not in (int, float)
            or not 0 <= start < end <= MAX_SECONDS):
        raise ValueError
    text, speaker = row.get("text", ""), row.get("speaker") or ""
    if not isinstance(text, str) or not isinstance(speaker, str):
        raise ValueError
    return (round(start * 1000.0), round(end * 1000.0),
            text.replace("\r\n", "\n").replace("\r", "\n"), speaker)


def _difference(rows: list[_CueKey], other: list[_CueKey]) -> tuple[int, str]:
    remaining = Counter(other)
    count = 0
    examples = []
    for number, key in enumerate(rows, 1):
        if remaining[key]:
            remaining[key] -= 1
            continue
        count += 1
        if count <= 2:
            hours, rest = divmod(key[0], 3600000)
            minutes, rest = divmod(rest, 60000)
            seconds, ms = divmod(rest, 1000)
            examples.append(f"#{number} {hours:02}:{minutes:02}:{seconds:02}.{ms:03}")
    return count, " · ".join(examples)


def _preview(original: Cues | None, snapshot: Snapshot) -> str:
    if original is None:
        return ""
    lines, typing = snapshot
    try:
        before = [_cue_key(row) for row in original]
        after = [_cue_key(row) for row in lines]
    except (KeyError, ValueError, OverflowError):
        return ""
    added, draft = _difference(after, before)
    removed, saved = _difference(before, after)
    result = ""
    if added or removed:
        result = "\n" + _("Draft only: {added} · Original only: {removed}", added=added, removed=removed)
        if draft:
            result += "\n" + _("Draft: {cues}", cues=draft)
        if saved:
            result += "\n" + _("Original: {cues}", cues=saved)
    if typing:
        result += "\n" + _("An unfinished line is saved.")
    return result


def _key(source: str, digest: bytes) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(source)) + digest).hexdigest()


def _base(folder: Path, source: str, key: str) -> Path:
    """Two full names pass the 259 characters of Windows inside a Store profile. Versions up to 2.9.0 used them."""
    name = _key(source, b"")
    old = folder / f"{name}-{key}.base"
    return old if old.exists() else folder / f"{name[:16]}-{key}.base"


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

    def __init__(self, source: str, stamp: FileStamp, original: Cues | None = None,
                 raw: bytes | None = None) -> None:
        self.source = os.path.abspath(source)
        self.key = _key(self.source, stamp[2])
        self.original = original or []
        self.baseline = original
        self.opened = raw if raw is not None or original is None else Path(source).read_bytes()
        self.base: bytes | None = None
        self.prefix = _key(self.source, b"")[:16]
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

    def preserve(self) -> None:
        """Verify the index base before publishing the first draft on the writer thread."""
        raw = self.opened
        if raw is None:
            return
        if _key(self.source, hashlib.sha256(raw).digest()) != self.key:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        path = _base(self.folder, self.source, self.key)
        if not path.exists():
            try:
                write_atomically(str(path), raw, create_only=True)
            except FileExistsError:
                pass  # Another viewer published first. Verify its bytes below.
        if _regular(path).st_size != len(raw) or path.read_bytes() != raw:
            raise OSError("Could not verify the recovery base")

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
                        if _base(self.folder, source, record["source"]).exists():
                            continue
                        stamp = file_stamp(source)
                        if stamp is None or _key(source, stamp[2]) == record["source"]:
                            continue
                if _regular(path).st_mtime < cutoff:
                    _retire(path, info, hashlib.sha256(raw).digest())
            except (OSError, ValueError, RecursionError):
                continue

    def read(self) -> Snapshot | None:
        if found := self._read_key(self.key, self.original):
            return found
        for path in self.folder.glob(self.prefix + "*.base"):
            key = path.stem[-64:]
            if not re.fullmatch("([0-9a-f]{16}|[0-9a-f]{64})-[0-9a-f]{64}", path.stem):
                continue
            try:
                info = _regular(path)
                pending = any(self.folder.glob(key + "-*.draft"))
                if pending and key == self.key:
                    continue
                if not pending and (info.st_mtime >= time.time() - _KEEP_SECONDS
                                    or any(self.folder.glob(key + "-*.declined"))):
                    continue
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).digest()
                if _key(self.source, digest) != key:
                    continue
                if not pending:
                    with transcript_locks(str(path)):
                        if not any(self.folder.glob(key + "-*.draft")):
                            _retire(path, info, digest)
                    continue
                original = [x for x in json.loads(raw.decode("utf-8-sig")) if isinstance(x, dict)]
                if found := self._read_key(key, original):
                    self.base = raw
                    self.baseline = original
                    return found
            except (OSError, ValueError, RecursionError):
                continue
        return None

    def _read_key(self, key: str, original: Cues) -> Snapshot | None:
        candidates: list[tuple[int, Path]] = []
        for path in self.folder.glob(key + "-*.draft"):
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
                if not isinstance(record, dict) or record.get("source") != key:
                    continue
                pid = record.get("pid")
                if type(pid) is not int or pid_alive(pid):
                    continue
                lines = record.get("lines")
                if not isinstance(lines, list) or not lines or not all(
                    isinstance(x, dict) or (type(x) is int and 0 <= x < len(original)) for x in lines
                ):
                    continue
                cues = [original[x] if type(x) is int else x for x in lines]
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
        key = self.previous[0].name[:64] if suffix == "declined" and self.previous else self.key
        path = self.folder / f"{key}-{uuid4().hex}.{suffix}"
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
                    base = _base(self.folder, self.source, self.key)
                    with transcript_locks(str(base)) if active is None else nullcontext():
                        if active is None:
                            self.preserve()
                        self.path, info, digest = self._publish(data.encode("ascii"), "draft")
                    self._active = info, digest
                if active:
                    _retire(old_path, *active)
                    if cues is None:
                        self._active = None
                # Retire only the exact crash copy accepted here, after its replacement is safe.
                if (self.accepted or self.declined) and self.previous and self._previous_info:
                    # A separate viewer still needs its original recovery entry
                    # until the user saves or discards that copy.
                    if cues is not None and not self.previous[0].name.startswith(self.key):
                        self.failed = False
                        continue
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
        self.store = Recovery(viewer.json_path, viewer._disk_stamp, viewer.segments,
                              getattr(viewer, "_opened_bytes", None))
        self.copy_path = Path(self.store.source).with_name(f"recovered-{uuid4().hex[:12]}.json")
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

    def _unchanged(self, snapshot: Snapshot) -> bool:
        v = self.viewer
        if getattr(v, "_choosing_cue_edit", False):
            # Retry verification after Cancel. Saving changes the revision and invalidates this offer.
            self.found = snapshot
            return False
        return (not v._closing and v.segments is self.original and v._disk_stamp == self.stamp
                and not v._ear and not v._cue_drafts)

    def _verify(self, snapshot: Snapshot, *, accepted: bool) -> None:
        """Check the transcript and the chosen draft off Tk on both sides of the prompt."""
        v = self.viewer
        done = Event()
        matches = False
        preview = ""

        def read() -> None:
            nonlocal matches, preview
            try:
                previous = self.store.previous
                info = self.store._previous_info
                if previous is not None and info is not None and file_stamp(self.store.source) == self.stamp:
                    path, digest = previous
                    matches = _verified(path, info, digest) is not None
                    if matches and not accepted:
                        preview = _preview(self.store.baseline, snapshot)
            except OSError:
                # The draft may already have been recovered by another viewer.
                pass
            finally:
                done.set()

        def poll() -> None:
            self.checking = None
            if not self._unchanged(snapshot):
                return
            if not done.is_set():
                self.checking = v.after(30, poll)
                return
            if not matches:
                return
            if accepted:
                target = self
                if self.store.base is not None:
                    from app.dialogs.transcript_viewer import open_viewer
                    path = str(self.copy_path)
                    try:
                        stamp = write_atomically(path, self.store.base, create_only=True)
                        copy = open_viewer(v.master, path, allow_media_guess=False, output_paths=[path])
                    except OSError:
                        notify(v, _("Save failed"), "warning")
                        return
                    if not copy or copy._disk_stamp != stamp or not copy._recovery:
                        return
                    target = copy._recovery
                    target.store.previous = self.store.previous
                    target.store._previous_info = self.store._previous_info
                lines, typing = snapshot
                target.store.accepted = True
                target.viewer._apply_edit(lines, _("Recover corrections"))
                if typing:
                    target.viewer._correct_by_ear(*typing)
                target._snapshot()
                return
            recover = messagebox.askyesno(
                _("Unsaved transcript edits"), _("Recover the unsaved corrections?") + preview +
                ("\n" + _("Recovery copy: {path}", path=str(self.copy_path)) if self.store.base else ""), parent=v,
            )
            if not self._unchanged(snapshot):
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
            snapshot, self.found = self.found, None
            if self._unchanged(snapshot):
                self._verify(snapshot, accepted=False)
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
