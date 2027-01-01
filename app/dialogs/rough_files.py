"""One transcript revision, one soundtrack, and an atomic directory per finished edit."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import tempfile
from contextlib import suppress
from pathlib import Path
from threading import Event
from typing import Any, Callable

from app.dialogs import share_page, viewer_exports, viewer_sound
from core import media_audio, rough_render
from core.paths import publish_new_file
from core.rough_cut import Clock, Row, Script


Result = tuple[Path, Clock, Callable[[], None] | None]


class Job:
    def __init__(self, source: Path, path: Path, stamp: viewer_exports.FileStamp, recording: Any,
                 track: int | None, rows: list[Row], cancel: Event):
        self.source, self.path, self.stamp = source, path, stamp
        self.cancel = cancel
        share_page.verify_source(recording, str(source))
        self.identity = media_audio.repair_identity(source)
        self.digest = media_audio.selected_digest(source, self.identity)
        self.info = rough_render.probe(source, track, cancel)
        self.track = self.info.ordinal if track is None else track
        self.script = Script(rows, self.info.duration)
        self.verify()
        # A new revision gets its own name. Never replace a mismatched or malformed list.
        key = [1, stamp[2].hex(), self.digest, self.identity, self.track, self.info.duration]
        self.key = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        # Linux limits a name to 255 bytes, and one Chinese or Thai character takes three.
        stem = path.stem[:80].encode("utf-8", "surrogateescape")[:228].decode("utf-8", "ignore")
        self.side = path.with_name(f"{stem}.{self.key[:16]}.rough-cut")
        self.side_stamp = viewer_exports.file_stamp(str(self.side))
        self.omitted: set[int] = set()
        if self.side_stamp is not None:
            state = json.loads(self.side.read_bytes())
            ids = state["omit"]
            if (state["revision"] != self.key or not isinstance(ids, list)
                    or any(type(i) is not int or not 0 <= i < len(self.script.items) for i in ids)
                    or state.get("seconds") != [list(pair) for pair in self.script.cuts(set(ids))]
                    or viewer_exports.file_stamp(str(self.side)) != self.side_stamp):
                raise ValueError("Invalid cut list")
            self.omitted = set(ids)

    def verify(self) -> None:
        if (not self.digest or media_audio.selected_digest(self.source, self.identity) != self.digest
                or viewer_exports.file_stamp(str(self.path)) != self.stamp):
            raise viewer_exports.ChangedWhileBuilding(str(self.path))

    def save(self, ids: set[int]) -> None:
        self.verify()
        data = json.dumps(dict(revision=self.key, omit=sorted(ids),
                               seconds=self.script.cuts(ids))).encode()
        self.side_stamp = viewer_exports.write_atomically(
            str(self.side), data, expect_stamp=self.side_stamp, check_missing=self.side_stamp is None,
            source=(str(self.path), self.stamp))
        self.omitted = ids

    def make(self, root: Path, preview: bool, progress: Callable[[float], None]) -> Result:
        self.verify()
        size = self.info.duration * self.info.channels * self.info.rate * 3
        if not preview and self.info.video:
            size = self.identity[0] * 1.25
        if shutil.disk_usage(root).free < size + self.stamp[1] * 2 + 1024**2:
            raise OSError(errno.ENOSPC, "Not enough free space")
        cuts = rough_render.snap(self.source, self.track, self.script.cuts(self.omitted), self.cancel)
        cuts = self.script.adjust(self.omitted, cuts, self.info.rate)
        clock = Clock(cuts)
        rows = self.script.transcript(self.omitted, cuts)
        if not rows or clock(self.info.duration) <= 0:
            raise ValueError("Nothing left")
        stem = self.source.stem[:80] + "-cut"
        stage = Path(tempfile.mkdtemp(prefix=".rough-", dir=root))
        path = stage / (stem + (".wav" if preview else self.info.suffix))
        transcript: os.stat_result | None = None
        media: os.stat_result | None = None
        try:
            try:
                rough_render.render(self.source, self.track, cuts, path, self.cancel, progress)
            except FileExistsError:
                raise
            except BaseException:
                # A cancelled encoder may have started its own private partial file.
                with suppress(OSError):
                    media = path.lstat()
                raise
            media = path.lstat()
            if not preview:
                target = path.with_suffix(".json")
                data = json.dumps(rows, ensure_ascii=False, allow_nan=False, indent=2).encode()
                with target.open("xb") as file:
                    transcript = os.fstat(file.fileno())
                    file.write(data)
                    file.flush()
                    os.fsync(file.fileno())
                if target.read_bytes() != data:
                    raise OSError("Incomplete transcript")
            self.verify()
            if self.side_stamp != viewer_exports.file_stamp(str(self.side)):
                raise OSError("Cut list changed")
            if self.cancel.is_set():
                raise InterruptedError
            if preview:
                retire = viewer_sound._copy_cleanup(path)

                def cleanup() -> None:
                    with suppress(OSError):
                        retire()
                        stage.rmdir()

                return path, clock, cleanup
            # Windows rename, renameat2(RENAME_NOREPLACE) or renamex_np(RENAME_EXCL).
            # Both files appear together, even if the app exits before notification.
            for n in range(10000):
                folder = root / (stem if not n else f"{stem} ({n})")
                try:
                    publish_new_file(stage, folder)
                except FileExistsError:
                    continue
                return folder / path.name, clock, None
            raise FileExistsError
        except BaseException:
            for item, owned in ((path, media), (path.with_suffix(".json"), transcript)):
                if owned is not None:
                    with suppress(OSError):
                        if os.path.samestat(owned, item.lstat()):
                            item.unlink()
            with suppress(OSError):
                stage.rmdir()
            raise
