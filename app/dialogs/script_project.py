"""Source-bound timing decisions and verified, create-only script exports."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from threading import Event
from typing import Any

from app.dialogs import viewer_exports as files
from core import script_timing as timing


class NoMatch(ValueError):
    pass


class Changed(ValueError):
    pass


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _stamp(path: str) -> files.FileStamp:
    stamp = files.file_stamp(path)
    if stamp is None:
        raise Changed
    return stamp


def _read(path: Path, limit: int = 4_000_000) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError
    return data


def _identity(path: str) -> tuple[int, ...]:
    st = os.stat(path)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class Project:
    """Owned by one operation at a time. Store no transcript or script text."""

    def __init__(self, root: Path, script: str, media: str, transcript: str,
                 track: int | None, duration: int, cancel: Event):
        self.paths = script, media, transcript
        self.cancel = cancel
        self.duration = duration
        self.ids = tuple(map(_identity, self.paths))
        if self.ids[0][2] > 4_000_000:
            raise ValueError
        self.stamps = self._fingerprints()
        data = _read(Path(script))
        if sha256(data).digest() != self.stamps[0][2]:
            raise Changed
        self.lines = timing.parse(data)
        self.verify()
        batch = _digest(json.dumps([*map(os.path.normcase, self.paths), track]).encode())
        self.key = _digest(repr((self.stamps, duration, 1)).encode())
        # Two full names pass the 259 characters of Windows inside a Store profile. 2.9.0 wrote them elsewhere.
        folder, name = root / "script-timing" / batch, self.key
        if not folder.exists():
            folder, name = folder.with_name(batch[:32]), name[:32]
        self.state = folder / (name + ".json")
        self.stamp = files.file_stamp(str(self.state))
        self.changed = self.stamp is None and folder.exists() and any(folder.glob("*.json"))
        self.marks: list[timing.Mark] = []
        self.proposals: dict[int, tuple[int, int]] = {}
        self.receipt = ""
        self.saved = False
        self.manual = False
        self.omitted: dict[str, timing.Mark] = {}
        if self.stamp:
            raw = _read(self.state, 12_000_000)
            if sha256(raw).digest() != self.stamp[2]:
                raise Changed
            obj = json.loads(raw)
            payload = obj["payload"]
            if _digest(payload.encode()) != obj["digest"]:
                raise Changed
            key, marks, self.receipt, self.saved, self.manual, self.omitted, *extra = json.loads(payload)
            if extra:
                for index, (a, b) in extra[0].items():
                    if not (type(a) is int and type(b) is int and 0 <= a < b <= duration
                            and 0 <= int(index) < len(self.lines)):
                        raise Changed
                    self.proposals[int(index)] = a, b
            if key != self.key or len(marks) != len(self.lines):
                raise Changed
            for pair in marks:
                if pair is not None and (len(pair) != 2 or any(
                        t is not None and (type(t) is not int or not 0 <= t <= duration) for t in pair)):
                    raise Changed
                self.marks.append(None if pair is None else (pair[0], pair[1]))

            if self.saved:
                content = timing.render(self.lines, self.marks, self.duration)
                result = files.file_stamp(self.receipt)
                self.saved = bool(result and result[2] == sha256(content).digest())

    def _fingerprints(self) -> tuple[files.FileStamp, ...]:
        result = []
        for path in self.paths:
            digest = sha256()
            with open(path, "rb") as stream:
                st = os.fstat(stream.fileno())
                while chunk := stream.read(1024 * 1024):
                    if self.cancel.is_set():
                        raise Changed
                    digest.update(chunk)
            result.append((st.st_mtime_ns, st.st_size, digest.digest()))
        return tuple(result)

    def verify(self, *, full: bool = False) -> None:
        if full and self.stamps != self._fingerprints():
            raise Changed
        if self.cancel.is_set() or self.ids != tuple(map(_identity, self.paths)):
            raise Changed

    def place(self, words: list[dict], force=None) -> None:
        if self.marks and not self.retryable():
            return
        items = timing.align(self.lines, words, self.cancel)
        if words and not any(item.span for item in items):
            heard = "".join(timing.key(w["word"]) for w in words)
            if not any(0 < len(k) < 8 and k in heard for k in map(timing.key, self.lines)):
                raise NoMatch
        if force:
            timing.refine(items, self.lines, force)
        marks: list[timing.Mark] = []
        self.proposals.clear()
        for i, item in enumerate(items):
            if item.span:
                a, b = (round(t*1000) for t in item.span)
                if 0 <= a < b <= self.duration:
                    if item.accepted:
                        marks.append((a, b))
                        continue
                    self.proposals[i] = a, b
            marks.append((None, None))
        self.manual = not any(item.accepted for item in items)
        self.verify(full=True)
        self._store(marks)

    def retryable(self) -> bool:
        return self.manual and not self.proposals and all(mark == (None, None) for mark in self.marks)

    def restore(self, index: int) -> timing.Mark:
        old = self.omitted.get(str(index))
        return (old[0], old[1]) if old else (None, None)

    def _store(self, marks: list[timing.Mark], receipt: str = "", saved: bool = False) -> None:
        self.verify()
        omitted = self.omitted.copy()
        for i, (before, after) in enumerate(zip(self.marks, marks)):
            if before is not None and after is None:
                omitted[str(i)] = before
            elif after is not None:
                omitted.pop(str(i), None)
        payload = json.dumps([self.key, marks, receipt, saved, self.manual, omitted, self.proposals])
        data = json.dumps(dict(payload=payload, digest=_digest(payload.encode()))).encode()
        self.state.parent.mkdir(parents=True, exist_ok=True)
        stamp = files.write_atomically(str(self.state), data, self.stamp, check_missing=True)
        if _stamp(str(self.state)) != stamp:
            raise Changed
        self.omitted = omitted
        self.stamp, self.marks, self.receipt, self.saved = stamp, marks, receipt, saved

    def edit(self, i: int, mark: timing.Mark) -> None:
        if mark and any(t is not None and not 0 <= t <= self.duration for t in mark):
            raise ValueError
        marks = self.marks.copy()
        marks[i] = mark
        self._store(marks)

    def suggested(self, i: int) -> tuple[int, int] | None:
        """The proposed times of a line that is still open, with an edge the person set kept."""
        mark, proposal = self.marks[i], self.proposals.get(i)
        if mark and proposal and None in mark:
            a, b = mark
            return (proposal[0] if a is None else a, proposal[1] if b is None else b)
        return None

    def adopt(self) -> None:
        """Take every remaining suggestion in one stored step."""
        self._store([self.suggested(i) or mark for i, mark in enumerate(self.marks)])

    def publish(self, path: str) -> None:
        if not path.lower().endswith(".srt") or not os.path.isabs(path):
            raise ValueError
        script, _, transcript = self.paths
        if os.path.normcase(os.path.splitext(path)[0]) == os.path.normcase(os.path.splitext(transcript)[0]):
            raise FileExistsError
        content = timing.render(self.lines, self.marks, self.duration)
        self.verify(full=True)
        if os.path.lexists(path):
            raise FileExistsError
        self._store(self.marks, path)
        self.verify()
        stamp = files.write_atomically(path, content, create_only=True, source=(script, self.stamps[0]),
                                       before_create=self.verify)
        if _stamp(path) != stamp:
            raise Changed
        # Keep this receipt separate. History output membership lets later
        # transcript edits rewrite a matching SRT, losing the author's copy.
        self._store(self.marks, path, True)


def prepare(root: Path, script: str, media: str, transcript: str, track: int | None,
            rows: list[dict], stamp: files.FileStamp | None, source: Any, history: Any,
            model: str, cancel: Event) -> Project:
    from app.dialogs.share_page import verify_source
    from core import media_audio, script_asr, subtitle_qc

    verify_source(source, media)
    info = media_audio._probe(media, 10)
    duration = float(info["format"]["duration"])
    if track is None and len(info["streams"]) != 1:
        raise ValueError
    if not 0 < duration <= 43200 or not 0 <= (track or 0) < len(info["streams"]):
        raise ValueError
    project = Project(root, script, media, transcript, track, round(duration*1000), cancel)
    if stamp != project.stamps[2]:
        raise Changed
    if project.marks and not project.retryable():
        return project
    words = []
    if history and history.original_recording(media, transcript):
        if all(subtitle_qc.valid_word_times(row) for row in rows):
            words = [word for row in rows for word in row["words"]]
    if not words:
        words = script_asr.transcribe(media, model, track, cancel)
    project.place(words, lambda windows: script_asr.refine(media, model, track, cancel, windows))
    return project
