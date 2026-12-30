"""Portable voice notes. The note is user-owned from the moment it appears.

The recording digest identifies the same take after a move or crash. A small
intent beside it contains no paths. Reconcile each part on demand, never by
running jobs on startup or passing a take through the queue's finish hooks.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
from threading import Event
from typing import Any, Callable, Iterable, Iterator
import wave

from .convert import _stage_output_chunks
from .embedded_subtitles import local_video_or_subtitle
from .paths import publish_new_file, truncated_wave, windows_io_path
from .recording_recovery import has_marker, sync_directory

_BLOCK = 1 << 20


def _check(cancel: Event) -> None:
    if cancel.is_set():
        raise InterruptedError


def selection(path: Path, *, directory: bool = False) -> os.stat_result:
    if not local_video_or_subtitle(path, directory=directory):
        raise ValueError
    return path.lstat()


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return os.path.samestat(a, b) and (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def _blocks(path: Path, stamp: os.stat_result, cancel: Event) -> Iterator[bytes]:
    with path.open("rb") as stream:
        if not _same(stamp, os.fstat(stream.fileno())):
            raise ValueError
        while chunk := stream.read(_BLOCK):
            _check(cancel)
            yield chunk
    if not _same(stamp, selection(path)):
        raise ValueError


def _digest(path: Path, cancel: Event, stamp: os.stat_result | None = None) -> str:
    h = hashlib.sha256()
    for chunk in _blocks(path, stamp or selection(path), cancel):
        h.update(chunk)
    return h.hexdigest()


def _exists(path: Path) -> bool:
    try:
        selection(path)
        return True
    except FileNotFoundError:
        return False


def _folder(folder: Path, expected: os.stat_result) -> None:
    if not os.path.samestat(selection(folder, directory=True), expected):
        raise ValueError


def _publish(target: Path, chunks: Iterable[bytes], digest: str, cancel: Event,
             directory: os.stat_result) -> None:
    """Read back on both sides of the exclusive rename."""
    _check(cancel)
    _folder(target.parent, directory)
    if not _exists(target):
        part = Path(_stage_output_chunks(str(target), chunks))
        if os.name == "nt":
            # The staging helper uses an extended path internally. Run the
            # same local-drive and reparse checks as for the requested file.
            part = Path(str(part).removeprefix("\\\\?\\"))
        stamp = part.lstat()
        try:
            if _digest(part, cancel, stamp) != digest:
                raise ValueError
            _check(cancel)
            _folder(target.parent, directory)
            publish_new_file(part, Path(windows_io_path(str(target))))
            sync_directory(target.parent)
        finally:
            try:
                if _same(stamp, part.lstat()):
                    part.unlink()
            except FileNotFoundError:
                pass
    if _digest(target, cancel) != digest:
        raise FileExistsError


def _write(path: Path, data: bytes, cancel: Event, directory: os.stat_result) -> None:
    _publish(path, [data], hashlib.sha256(data).hexdigest(), cancel, directory)


def _read(path: Path, limit: int) -> bytes:
    if selection(path).st_size > limit:
        raise ValueError
    with path.open("rb") as stream:
        return stream.read(limit + 1)


def _playable(path: Path) -> None:
    if path.suffix.lower() == ".wav":
        with wave.open(str(path), "rb") as wav:
            if truncated_wave(path) or not wav.readframes(1):
                raise ValueError
    elif path.suffix.lower() == ".mp3":
        import av
        with av.open(str(path), format="mp3", options={"protocol_whitelist": "file"}) as stream:
            if not next(stream.decode(audio=0), None):
                raise ValueError
    else:
        raise ValueError


class Occupied(FileExistsError):
    """The linked text belongs to the person. Only offer a separate copy."""


class Note:
    def __init__(self, folder: Path, digest: str, suffix: str, directory: os.stat_result):
        self.directory = directory
        self.digest = digest
        self.key = digest[:24]
        self.path = folder / f"Voice-{self.key}.md"
        self.audio = folder / f"Recording-{self.key}{suffix}"
        self.transcript = folder / f"Transcript-{self.key}.md"
        self.receipt = folder / f".voice-{self.key}.txt"

    def _markdown(self) -> bytes:
        audio, transcript = self.audio.name, self.transcript.name
        return (f'<audio controls src="./{audio}"></audio>\n\n'
                f'[Transcript](./{transcript})\n\n'
                f'![[{audio}]]\n\n![[{transcript}]]\n').encode()

    def _intent(self) -> bytes:
        return f"{self.digest} {self.audio.suffix} {hashlib.sha256(self._markdown()).hexdigest()}".encode()

    def verify(self, cancel: Event) -> None:
        _check(cancel)
        _folder(self.path.parent, self.directory)
        if _read(self.receipt, 160) != self._intent() or _digest(self.audio, cancel) != self.digest:
            raise ValueError
        content = _read(self.path, 16 << 20)
        if any(link not in content for link in self._markdown().splitlines() if link):
            raise ValueError

    def _signed(self, body: bytes) -> bytes:
        # A self-contained checksum survives a kill before UI notification.
        digest = hashlib.sha256(self.digest.encode() + body).hexdigest()
        return f"<!-- {digest} -->\n".encode() + body

    def fill(self, transcribe: Callable[[], str], cancel: Event, *, revision: bool = False) -> Path:
        self.verify(cancel)
        if _exists(self.transcript) and not revision:
            data = _read(self.transcript, 64 << 20)
            body = data.partition(b"\n")[2]
            if not body.strip() or self._signed(body) != data:
                raise Occupied
            return self.transcript
        stamp = selection(self.audio)
        text = transcribe()
        _check(cancel)
        if not text.strip() or not _same(stamp, selection(self.audio)):
            raise ValueError
        self.verify(cancel)
        data = self._signed(text.encode("utf-8"))
        target = self.transcript
        if revision:
            tag = hashlib.sha256(data).hexdigest()[:12]
            target = target.with_stem(f"{target.stem}-{tag}")
        try:
            _write(target, data, cancel, self.directory)
        except FileExistsError:
            if revision:
                raise
            raise Occupied from None
        self.verify(cancel)
        return target


def create(source: Path, folder: Path, cancel: Event, *, expected: os.stat_result | None = None,
           directory: os.stat_result | None = None, watched: Iterable[str] = ()) -> Note:
    from .watcher import _is_inside

    _check(cancel)
    directory = directory or selection(folder, directory=True)
    _folder(folder, directory)
    if (has_marker(folder)
            or any(w and _is_inside(w, str(folder / "recording.wav")) for w in watched)):
        raise ValueError
    stamp = selection(source)
    if expected and not _same(stamp, expected):
        raise ValueError
    _playable(source)
    note = Note(folder, _digest(source, cancel, stamp), source.suffix.lower(), directory)
    recovering = _exists(note.receipt)
    if not recovering and any(_exists(p) for p in (note.path, note.audio, note.transcript)):
        raise FileExistsError
    if not _exists(note.audio) and shutil.disk_usage(folder).free < stamp.st_size:
        raise OSError("Insufficient space")
    _write(note.receipt, note._intent(), cancel, directory)
    _publish(note.audio, _blocks(source, stamp, cancel), note.digest, cancel, directory)
    if not _exists(note.path):
        if recovering:
            # An interrupted publication and a renamed note both leave a
            # receipt without its original name. Never create a second link.
            for candidate in folder.glob("*.md"):
                _check(cancel)
                if candidate == note.transcript or not local_video_or_subtitle(candidate):
                    continue
                with candidate.open("rb") as stream:
                    prefix = stream.read(16 << 20)
                if all(link in prefix for link in note._markdown().splitlines() if link):
                    note.path = candidate
                    break
        if not _exists(note.path):
            _write(note.path, note._markdown(), cancel, directory)
    note.verify(cancel)
    return note


def open_note(path: Path, cancel: Event) -> Note:
    """Explicit relink. Never follow links or use a path supplied by Markdown."""
    keys = set(re.findall(rb'src="\./Recording-([a-f0-9]{24})\.(?:wav|mp3)"', _read(path, 16 << 20)))
    if len(keys) != 1 or path.suffix.lower() != ".md":
        raise ValueError
    key = keys.pop().decode()
    if re.fullmatch(r"Voice-[0-9a-f]{24}\.md", path.name) and path.name != f"Voice-{key}.md":
        raise ValueError
    data = _read(path.with_name(f".voice-{key}.txt"), 160)
    fields = re.fullmatch(rb"([a-f0-9]{64}) (\.wav|\.mp3) [a-f0-9]{64}", data)
    if not fields or not fields[1].startswith(key.encode()):
        raise ValueError
    note = Note(path.parent, fields[1].decode(), fields[2].decode(), selection(path.parent, directory=True))
    note.path = path
    note.verify(cancel)
    return note


def recognize(path: str, model: str, language: str | None) -> list[tuple[float, float, str]]:
    """Child only. Keep at most five minutes of samples per Whisper call."""
    import av
    import numpy as np
    from faster_whisper import WhisperModel

    if not Path(model).is_dir():
        raise ValueError
    decoder = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=2,
                           local_files_only=True)
    rate = 16000
    rows = []
    offset = 0
    pcm = bytearray()

    def flush() -> None:
        nonlocal offset, language
        samples = np.frombuffer(pcm, "<i2").astype("float32") / 32768
        segments, info = decoder.transcribe(samples, language=language, beam_size=5,
                                             condition_on_previous_text=False)
        for segment in segments:
            if segment.text.strip():
                rows.append((offset / rate + segment.start, offset / rate + segment.end, segment.text))
        if language is None and rows:
            language = info.language
        offset += len(samples)
        pcm.clear()

    kind = {".wav": "wav", ".mp3": "mp3"}[Path(path).suffix.lower()]
    with av.open(path, format=kind, options={"protocol_whitelist": "file"}) as stream:
        convert = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in stream.decode(audio=0):
            for block in convert.resample(frame):
                pcm.extend(block.to_ndarray().tobytes())
            if len(pcm) >= 300 * rate * 2:
                flush()
        for block in convert.resample(None):
            pcm.extend(block.to_ndarray().tobytes())
        if pcm:
            flush()
    return rows


def transcribe(path: Path, config: dict[str, Any], language: str | None, cancel: Event) -> str:
    """Use only installed Live weights and the cancellable local reader."""
    from . import live_model, model_manager, reread
    from .writers import md

    slug = live_model.resolve_live_slug(config, language, "cpu")
    cfg = live_model.live_model_config(config, slug) if slug else config
    if (not cfg or cfg.get("transcribe_backend", "faster_whisper") != "faster_whisper"
            or model_manager.english_only_mismatch(cfg, str(cfg.get("whisper_model")), language)
            or not live_model.is_downloaded(cfg) or not reread.fits(str(cfg.get("whisper_model")))):
        raise ValueError
    rows = reread._run(dict(voice_note=True, parent_pid=os.getpid(), path=str(path),
                            model=cfg["model_path"], language=language), cancel)
    if not rows:
        raise ValueError
    # Spoken Markdown or HTML must never load remote images in the vault.
    segments = [{"start": row[0], "text": re.sub(r"([\\\[\]<>!`*_])", r"\\\1", row[2])} for row in rows]
    return md.write(segments)
