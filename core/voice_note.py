"""Portable voice notes. The note is user-owned from the moment it appears.

The recording digest identifies the same take after a move or crash. A small
intent beside it contains no paths. Reconcile each part on demand, never by
running jobs on startup or passing a take through the queue's finish hooks.
"""
from __future__ import annotations

import hashlib
from itertools import count
import os
from pathlib import Path
import re
import shutil
from threading import Event
from typing import Any, Callable, Iterable, Iterator
import wave

from .convert import _stage_output_chunks
from .embedded_subtitles import local_video_or_subtitle
from .media_types import MEDIA_EXTENSIONS
from .paths import publish_new_file, save_suggestion, truncated_wave, user_cache_dir, windows_io_path
from .recording_recovery import _lock, has_marker, sync_directory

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
            if os.name == "nt" and target.suffix == ".txt":
                # Explorer does not hide dotfiles. Change only our staging file.
                import ctypes
                import stat
                ctypes.windll.kernel32.SetFileAttributesW(windows_io_path(str(part)), stat.FILE_ATTRIBUTE_HIDDEN)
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
        if truncated_wave(path):
            raise ValueError
        try:
            with wave.open(str(path), "rb") as wav:
                if not wav.readframes(1):
                    raise ValueError
            return
        except wave.Error:
            pass  # Compressed WAV.
    with _open_audio(str(path)) as stream:
        if not stream.streams.audio or not next(stream.decode(audio=0), None):
            raise ValueError


def _open_audio(path: str) -> Any:
    import av
    return av.open(windows_io_path(path), format=_media_format(path), metadata_errors="replace",
                   options={"protocol_whitelist": "file"})


def sync_risk(folder: Path) -> bool:
    if not folder.is_absolute():
        return True
    roots = {Path(os.environ[key]) for key in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
             if os.environ.get(key)}
    for path in (folder, *folder.parents):
        name = path.name.casefold().replace(" ", "")
        if (path in roots or name.startswith(("onedrive", "dropbox", "icloud", "googledrive"))
                or name in ("com~apple~clouddocs", "mydrive")):
            return True
        try:
            (path / ".stfolder").lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False


def render(rows: list[dict]) -> str:
    from .writers import md

    def escape(text: str) -> str:
        return re.sub(r"([\\\[\]<>!\x60*_])", r"\\\1", text)

    return md.write([dict(start=row["start"], text=escape(row["text"]),
                          marked=row.get("marked"), speaker=escape(str(row.get("speaker") or "")))
                     for row in rows])


def _stem(title: str, number: str = "") -> str:
    # Safe in filenames, headings, HTML attributes and wiki embeds.
    clean = re.sub(r'[\\/:*?"<>|#%&!\[\]^\x60\x00-\x1f\u202a-\u202e\u2066-\u2069]', " ", title)
    clean = " ".join(clean.split()).strip(" .") or "Voice note"
    if re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", clean):
        clean = "_" + clean
    tail = number + " transcript (9999).md"
    return save_suggestion(clean, tail).removesuffix(tail).rstrip(" .") + number


def beside(source: Path, expected: os.stat_result, history: Any = None) -> str:
    """Reuse the normal timed export only when it belongs to this take."""
    for suffix in (".json", ".srt"):
        result = _adjacent(source, expected, source.with_suffix(suffix), history)
        if result:
            return result
    return ""


def _adjacent(source: Path, expected: os.stat_result, side: Path, history: Any) -> str:
    import json
    import sqlite3

    from .convert import _parse_bytes
    from .writers import srt
    from .writers.base import MAX_SECONDS

    try:
        stamp = selection(side)
        if stamp.st_mtime_ns < expected.st_mtime_ns or stamp.st_nlink != 1:
            return ""
        # A recorded mismatch (including clipped and failed runs) vetoes a
        # name match. Without history accept only a unique stem and WTS JSON.
        if history is not None and history.media_for_transcript(str(side)) is not None:
            if not history.original_recording(str(source), str(side)):
                return ""
        elif side.suffix != ".json" or any(
                p != source and p.stem.casefold() == source.stem.casefold()
                and p.suffix.lower() in MEDIA_EXTENSIONS for p in source.parent.iterdir()):
            return ""
        raw = _read(side, 16 << 20)
        if side.suffix == ".json":
            rows = json.loads(raw.decode("utf-8-sig"))
        else:
            rows = _parse_bytes(raw, str(side), keep_lines=True)
            if srt.write(rows) != raw.decode("utf-8-sig").replace("\r\n", "\n"):
                return ""
        if not isinstance(rows, list) or not rows:
            return ""
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("text"), str)
                    or not row["text"].strip() or row.get("audio_repaired")
                    or row.get("audio_track") not in (None, 0)
                    or type(row.get("start")) not in (float, int)
                    or type(row.get("end")) not in (float, int)
                    or not 0 <= row["start"] <= row["end"] <= MAX_SECONDS):
                return ""
            row["text"].encode("utf-8")
        if _same(stamp, selection(side)) and _same(expected, selection(source)):
            return render(rows)
    except (OSError, ValueError, RecursionError, sqlite3.Error):
        pass
    return ""


class Occupied(FileExistsError):
    """The linked text belongs to the person. Only offer a separate copy."""


class Note:
    def __init__(self, folder: Path, digest: str, suffix: str, directory: os.stat_result, stem: str = ""):
        self.directory = directory
        self.digest = digest
        self.key = digest[:24]
        self.stem = stem  # Empty for the original digest-only receipt.
        self.path = folder / (f"{stem}.md" if stem else f"Voice-{self.key}.md")
        self.audio = folder / ((stem or f"Recording-{self.key}") + suffix)
        self.transcript = folder / (f"{stem} transcript.md" if stem else f"Transcript-{self.key}.md")
        self.receipt = folder / f".voice-{self.key}.txt"

    def _links(self) -> str:
        audio, transcript = self.audio.name, self.transcript.name
        href = transcript.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        return (f'<audio controls src="./{audio.replace(" ", "%20")}"></audio>\n\n'
                f'[Transcript](./{href})\n\n'
                f'![[{audio}]]\n\n![[{transcript}]]\n')

    def _markdown(self) -> bytes:
        title = f"# {self.stem}\n\n<!-- {self.receipt.name} -->\n\n" if self.stem else ""
        return (title + self._links()).encode()

    def _intent(self) -> bytes:
        tail = f" {self.stem}" if self.stem else ""
        return f"{self.digest} {self.audio.suffix} {hashlib.sha256(self._markdown()).hexdigest()}{tail}".encode()

    def _matches(self, content: bytes) -> bool:
        return ((not self.stem or f"<!-- {self.receipt.name} -->".encode() in content)
                and all(link in content for link in self._links().encode().splitlines() if link))

    def verify(self, cancel: Event) -> None:
        _check(cancel)
        _folder(self.path.parent, self.directory)
        if _read(self.receipt, 1024) != self._intent() or _digest(self.audio, cancel) != self.digest:
            raise ValueError
        if not self._matches(_read(self.path, 16 << 20)):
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
            for n in count(2):
                target = self.transcript.with_stem(f"{self.transcript.stem} ({n})")
                if not _exists(target) or _read(target, 64 << 20) == data:
                    break
        try:
            _write(target, data, cancel, self.directory)
        except FileExistsError:
            if revision:
                raise
            raise Occupied from None
        self.verify(cancel)
        return target


def _restore(receipt: Path, directory: os.stat_result) -> Note:
    fields = _read(receipt, 1024).decode().split(" ", 3)
    if len(fields) < 3 or not re.fullmatch("[0-9a-f]{64}", fields[0]) or fields[1] not in MEDIA_EXTENSIONS:
        raise ValueError
    stem = fields[3] if len(fields) == 4 else ""
    if stem and _stem(stem) != stem:
        raise ValueError
    note = Note(receipt.parent, fields[0], fields[1], directory, stem)
    if note.receipt != receipt or note._intent() != " ".join(fields).encode():
        raise ValueError
    return note


def create(source: Path, folder: Path, cancel: Event, *, expected: os.stat_result | None = None,
           directory: os.stat_result | None = None, watched: Iterable[str] = (),
           title: str = "") -> Note:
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
    if source.suffix.lower() not in MEDIA_EXTENSIONS:
        raise ValueError
    _playable(source)
    digest = _digest(source, cancel, stamp)
    # Serialize only the reservation, never the recording copy. An intent
    # without audio still owns its name after a crash.
    cache = user_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / "voice-note.lock").open("a+b") as lock:
        _lock(lock)
        receipt = folder / f".voice-{digest[:24]}.txt"
        recovering = _exists(receipt)
        if recovering:
            note = _restore(receipt, directory)
            if note.digest != digest:
                raise ValueError
        else:
            reserved = set()
            for entry in folder.glob(".voice-*.txt"):
                _check(cancel)
                if re.fullmatch(r"\.voice-[a-f0-9]{24}\.txt", entry.name):
                    try:
                        other = _restore(entry, directory)
                    except (ValueError, OSError):
                        # A damaged unrelated receipt cannot claim a name.
                        # Existing files are still protected individually.
                        continue
                    reserved.update((other.path, other.audio, other.transcript))
            for n in count(1):
                _check(cancel)
                name = _stem(title or source.stem, "" if n == 1 else f" ({n})")
                note = Note(folder, digest, source.suffix.lower(), directory, name)
                if not any(p in reserved or _exists(p) for p in (note.path, note.audio, note.transcript)):
                    break
        if not _exists(note.audio) and shutil.disk_usage(folder).free < stamp.st_size:
            raise OSError("Insufficient space")
        _write(note.receipt, note._intent(), cancel, directory)
    _publish(note.audio, _blocks(source, stamp, cancel), note.digest, cancel, directory)
    if not _exists(note.path):
        if recovering:
            # An interrupted publication and a renamed note both leave a
            # receipt without its original name. Never create a second link.
            for candidate in folder.iterdir():
                _check(cancel)
                if (candidate.suffix.lower() != ".md" or candidate == note.transcript
                        or not local_video_or_subtitle(candidate)):
                    continue
                with candidate.open("rb") as stream:
                    prefix = stream.read(16 << 20)
                if note.receipt.name.encode() in prefix or note._links().splitlines()[0].encode() in prefix:
                    note.path = candidate
                    break
        if not _exists(note.path):
            _write(note.path, note._markdown(), cancel, directory)
    note.verify(cancel)
    return note


def open_note(path: Path, cancel: Event) -> Note:
    """Explicit relink. Never follow links or use a path supplied by Markdown."""
    body = _read(path, 16 << 20)
    keys = set(re.findall(rb'<!-- \.voice-([a-f0-9]{24})\.txt -->', body))
    if not keys:
        keys = set(re.findall(rb'src="\./Recording-([a-f0-9]{24})\.(?:wav|mp3)"', body))
    if len(keys) != 1 or path.suffix.lower() != ".md":
        raise ValueError
    key = keys.pop().decode()
    note = _restore(path.with_name(f".voice-{key}.txt"), selection(path.parent, directory=True))
    if not note.stem and re.fullmatch(r"Voice-[0-9a-f]{24}\.md", path.name) and path != note.path:
        raise ValueError
    note.path = path
    note.verify(cancel)
    return note


def recognize(path: str, model: str, language: str | None, *, backend: str = "faster_whisper",
              device: str = "auto", compute_type: str = "int8",
              options: dict[str, Any] | None = None) -> list[tuple[float, float, str]]:
    """Private reader child. Never install an engine or download weights."""
    from . import hardware, offline

    offline.set_offline(True)
    offline.install_network_guard()
    if backend != "faster_whisper":
        _media_format(path)
        engine = _local_engine(backend, model, options or {})
        if not engine.load():
            raise ValueError
        segments, _ = engine.transcribe_to_segments(path, language=language)
        return [(seg["start"], seg["end"], seg["text"]) for seg in segments if seg["text"].strip()]

    import av
    import numpy as np
    from faster_whisper import WhisperModel

    if not Path(model).is_dir():
        raise ValueError
    if device == "cuda":
        hardware.prepare_cuda_runtime()
    decoder = WhisperModel(model, device=device, compute_type=compute_type, local_files_only=True)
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

    with _open_audio(path) as stream:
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


def _media_format(path: str | Path) -> str:
    """Force a recording demuxer so renamed playlists cannot load other files."""
    suffix = Path(path).suffix.lower()
    for kind, extensions in (
        ("mov", ".mp4 .m4a .mov .m4v .3gp"), ("matroska", ".mkv .webm .mka"),
        ("ogg", ".ogg .oga .opus"), ("mpegts", ".ts .m2ts .mts"),
        ("mpeg", ".mpg .mpeg .vob"), ("asf", ".wma .wmv"),
    ):
        if suffix in extensions.split():
            return kind
    if suffix in (".wav", ".mp3", ".flac", ".aac", ".aiff", ".avi", ".flv"):
        return suffix[1:]
    raise ValueError


def _local_engine(name: str, model: str, options: dict[str, Any]) -> Any:
    from . import distribution

    if distribution.is_store_build():
        raise ValueError
    if name == "whisper_cpp":
        from .backends.whisper_cpp import WhisperCppBackend
        return WhisperCppBackend(model_path=Path(model))
    if name == "mlx_whisper":
        from .backends.mlx_whisper_be import MlxWhisperBackend
        return MlxWhisperBackend(config=options)
    if name == "nvidia_asr":
        from .backends.nvidia_asr import NvidiaAsrBackend
        return NvidiaAsrBackend(config=options)
    if name == "kirinki":
        from .backends.kirinki_be import Kirinki
        return Kirinki(model)
    if name == "tinyasr":
        from .backends.tinyasr import TinyASR
        return TinyASR(model)
    raise ValueError


class LocalEngineNeeded(ValueError):
    """No compatible local speech model is installed for this note."""


def _installed_local(config: dict[str, Any], language: str | None) -> dict[str, Any]:
    from . import distribution, live_model, model_manager, reread
    from .backends import mlx_whisper_be as mlx

    selected = str(config.get("whisper_model") or model_manager.DEFAULT_MODEL_SLUG)
    alternate = not distribution.is_store_build()
    for slug in dict.fromkeys([selected, *(key for key, _ in model_manager.catalog_models(config))]):
        if model_manager.english_only_mismatch(config, slug, language):
            continue
        if slug == selected and live_model.is_downloaded(config) and reread.fits(slug):
            return dict(config, transcribe_backend="faster_whisper")
        candidate = live_model.live_model_config(config, slug)
        if candidate and live_model.is_downloaded(candidate) and reread.fits(slug):
            return candidate
        if alternate and candidate and mlx.usable_for(candidate) and mlx.model_present(candidate) and reread.fits(slug):
            return dict(candidate, transcribe_backend="mlx_whisper")
    if alternate:
        from .backends import tinyasr, whisper_cpp
        from . import language_models as lm

        code = lm.tiny_language(language)
        if code and tinyasr.find_deno() and tinyasr.verified(code) and reread.fits("tiny"):
            return dict(config, transcribe_backend="tinyasr")
        path = whisper_cpp.model_path_for_load(str(config.get("hub_folder") or ""))
        if (whisper_cpp.default_model_present(path) and not whisper_cpp.processor_blocked()
                and whisper_cpp.is_available() and reread.fits(path.name)):
            return dict(config, transcribe_backend="whisper_cpp")
        row = lm.for_language(language)
        if (row and row.engine == lm.ENGINE_TRANSFORMERS and lm.installed_here(row, config)
                and reread.fits(Path(row.model).name)):
            return dict(config, transcribe_backend="nvidia_asr", nvidia_asr_model_id=row.model)
    raise LocalEngineNeeded


def transcribe(path: Path, config: dict[str, Any], language: str | None, cancel: Event,
               *, report: Callable[[str], None] | None = None) -> str:
    """Use the file job's selection. Only engine settings cross the reader pipe."""
    from . import hardware, live_model, model_manager, reread

    _check(cancel)
    backend = str(config.get("transcribe_backend") or "faster_whisper").strip().lower()
    if backend in ("scribe", "cloud_stt", "google_cloud_stt"):
        config = _installed_local(config, language)
        backend = config["transcribe_backend"]
    slug = str(config.get("whisper_model") or model_manager.DEFAULT_MODEL_SLUG)
    if backend in ("faster_whisper", "mlx_whisper") and model_manager.english_only_mismatch(config, slug, language):
        raise ValueError
    options: dict[str, Any] = {}
    compute = "int8"
    if backend == "faster_whisper":
        if not live_model.is_downloaded(config):
            raise ValueError
        name, model = "Faster-Whisper", str(config["model_path"])
        device, compute = hardware.detect_device_for(config)
    elif backend == "whisper_cpp":
        from .backends.whisper_cpp import model_path_for_load
        model = str(model_path_for_load(str(config.get("hub_folder") or "")))
        name, slug, device = "whisper.cpp", Path(model).name, "cpu"
    elif backend == "mlx_whisper":
        name, model, device = "MLX Whisper", slug, "mlx"
        options = dict(whisper_model=slug, hub_folder=str(config.get("hub_folder") or ""))
    elif backend == "nvidia_asr":
        from .backends.nvidia_asr import DEFAULT_MODEL_ID
        options = {key: config[key] for key in ("nvidia_asr_device", "nvidia_asr_dtype",
                   "nvidia_asr_model_id", "nvidia_asr_chunk_seconds") if key in config}
        model = str(options.get("nvidia_asr_model_id") or DEFAULT_MODEL_ID)
        name, slug, device = "NVIDIA ASR", Path(model).name, str(options.get("nvidia_asr_device") or "auto")
    elif backend == "kirinki":
        from .language_models import KIRINKI_LABEL, kirinki_language
        model = kirinki_language(language)
        if not model:
            raise ValueError
        name, slug, device = KIRINKI_LABEL, model, "cpu"
    elif backend == "tinyasr":
        from .language_models import TINY_LANGUAGES, tiny_language
        model = tiny_language(language)
        if not model:
            raise ValueError
        name, slug, device = "TinyASR", TINY_LANGUAGES[model].model, "cpu"
    else:
        raise ValueError
    if not reread.fits("tiny" if backend in ("tinyasr", "kirinki") else slug):
        raise ValueError
    if report:
        report(f"{name} · {slug} · {device.upper()}")
    rows = reread._run(dict(voice_note=True, parent_pid=os.getpid(), path=str(path),
                            backend=backend, model=model, language=language,
                            device=device, compute_type=compute, options=options), cancel)
    _check(cancel)
    if not rows:
        raise ValueError
    return render([{"start": row[0], "end": row[1], "text": row[2]} for row in rows])
