"""Two local speech passes on one timeline, with verified per-side recovery."""
from __future__ import annotations

import hashlib
import json
import os
import logging
from pathlib import Path
from contextlib import ExitStack
from typing import Any, Callable
import wave

from . import _checkpoint, media_audio, task_settings
from .task import TranscriptionTask


def _encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")


def _receipt(run_id: str) -> Path:
    name = hashlib.sha256(run_id.encode()).hexdigest()
    return _checkpoint.partials_dir() / "channels" / (name + ".publishing")


def require_unpublished(run_id: str) -> None:
    """An interrupted export may already own outputs, even before the first receipt."""
    try:
        _receipt(run_id).lstat()
    except FileNotFoundError:
        return
    raise OSError("Check the previous output files before starting again.")


def history_saved(run_id: str) -> None:
    try:
        path = _receipt(run_id)
        if path.read_bytes().startswith(_encode(run_id) + b"\n"):
            path.unlink()
    except OSError:
        pass


class Side:
    """A complete raw decode, including an explicitly empty (silent) result."""

    def __init__(self, folder: Path, index: int):
        self.path = folder / f"side-{index}.json"
        self.check: Callable[[], None] | None = None
        self.stamp: os.stat_result | None = None
        self.digest = b""
        self.partial = self.path.with_suffix(".partial")
        self.pending: list[dict] = []
        self.index = index

    def keep_prefix(self, task: TranscriptionTask) -> None:
        """Also called by the cancel timer before a blocked worker exits."""
        if self.index or not self.pending or task._finished_copy:
            return
        from app.i18n import _, plain
        from . import transcriber as t

        try:
            rows = [dict(row, speaker=plain(_("Left"))) for row in self.pending]
            task._finished_copy = t._keep_output_recovery(
                task.file_path, rows, task.detected_language, None, "Incomplete left channel")
            t._tell_kept_text(task)
        except Exception:
            task.checkpoint_failures += 1
            logging.getLogger(__name__).warning("Could not keep a channel recovery copy", exc_info=True)

    def prefix(self, rows: list[dict], cursor: float) -> None:
        # Keep the readable prefix on interruption. Re-decode an incomplete
        # side from zero on retry so Whisper has exactly the original context.
        from .config import _write_text_atomic

        self.pending = rows
        try:
            data = dict(rows=rows, cursor=cursor, side=self.path.name)
            _write_text_atomic(self.partial, _encode(data).decode("utf-8"))
        except (OSError, ValueError, TypeError):
            logging.getLogger(__name__).warning("Could not save an incomplete channel")

    def read(self) -> dict[str, Any]:
        self.stamp = self.path.lstat()
        data = self.path.read_bytes()
        self.digest = hashlib.sha256(data).digest()
        try:
            record = json.loads(data)
            result = record["result"]
            if (record["key"] == self.path.parent.name + "/" + self.path.name
                    and record["checksum"] == hashlib.sha256(_encode(result)).hexdigest()
                    and isinstance(result["rows"], list)):
                return result
        except (TypeError, ValueError, KeyError):
            pass
        # Preserve the bad bytes for inspection without poisoning all future retries.
        from .convert import _publish_new_output, _retire_unchanged

        kept = _publish_new_output(str(self.path.with_suffix(".damaged")), data)
        if Path(kept).read_bytes() == data:
            _retire_unchanged(str(self.path), self.stamp, self.digest)
        raise OSError("Could not verify the saved channel.")

    def save(self, rows: list[dict], language: str, probability: float) -> None:
        from .convert import _install_new_output, _remove_staging, _stage_output

        self.pending = rows
        if self.check:
            self.check()
        result = dict(rows=rows, language=language, probability=probability)
        data = _encode(dict(key=self.path.parent.name + "/" + self.path.name, result=result,
                            checksum=hashlib.sha256(_encode(result)).hexdigest()))
        staged = _stage_output(str(self.path), data)
        try:
            with open(staged, "r+b") as out:
                _checkpoint._strict_sync(out)
            if _install_new_output(staged, str(self.path)):
                staged = ""
        finally:
            if staged:
                _remove_staging(staged)
        self.read()
        if self.digest != hashlib.sha256(data).digest():
            raise OSError("Could not verify the saved channel.")

    def retire(self) -> None:
        from .convert import _retire_unchanged

        if self.stamp:
            try:
                _retire_unchanged(str(self.path), self.stamp, self.digest)
                if self.partial.is_file():
                    stamp = self.partial.lstat()
                    data = self.partial.read_bytes()
                    if json.loads(data).get("side") == self.path.name:
                        _retire_unchanged(str(self.partial), stamp, hashlib.sha256(data).digest())
            except (OSError, ValueError, AttributeError):
                logging.getLogger(__name__).warning("Could not retire a saved channel")


def _discard(path: Path, stamp: os.stat_result) -> None:
    try:
        now = path.lstat()
        if os.path.samestat(now, stamp) and (os.name != "nt" or now.st_ctime_ns == stamp.st_ctime_ns):
            path.unlink()
    except OSError:
        pass


def _split(task: TranscriptionTask, stack: ExitStack) -> tuple[list[Path], str, int]:
    """Deinterleave bounded PCM blocks after one decode, before any mono repair."""
    import av
    import numpy as np

    def check() -> None:
        if task.cancelled:
            raise media_audio.AudioPreparationCancelled

    ordinal = media_audio.audio_ordinal(task.audio_track)
    if ordinal is None or task.repair_name:
        raise ValueError("Select a stereo track in the original recording.")
    with av.open(task.file_path, mode="r", metadata_errors="ignore") as media:
        tracks = media.streams.audio
        if ordinal >= len(tracks) or tracks[ordinal].codec_context.channels != 2:
            raise ValueError("Select a stereo track in the original recording.")
    folder = _checkpoint.scratch_dir()
    paths = []
    with ExitStack() as files:
        stereo = media_audio.prepare_audio_track(task.file_path, ordinal, folder, lambda: task.cancelled, stereo=True)
        files.callback(_discard, stereo, stereo.lstat())
        source = files.enter_context(wave.open(str(stereo), "rb"))
        frames = source.getnframes()
        writers = []
        for _ in range(2):
            path, limit = media_audio._new_copy(folder)
            stack.callback(_discard, path, path.lstat())
            if 4 * frames + 88 > limit:
                raise media_audio.RepairSpaceError("Not enough free space for temporary audio.")
            paths.append(path)
            output = files.enter_context(wave.open(str(path), "wb"))
            output.setparams((1, 2, 16000, frames, "NONE", ""))
            writers.append(output)
        digest = hashlib.sha256()
        for at in range(0, frames, 65536):
            check()
            block = source.readframes(65536)
            if len(block) != 4 * min(frames - at, 65536):
                raise OSError("Incomplete stereo audio.")
            digest.update(block)
            samples = np.frombuffer(block, dtype="<i2")
            for index, writer in enumerate(writers):
                writer.writeframesraw(samples[index::2].tobytes())
    return paths, digest.hexdigest(), frames


def transcribe(task: TranscriptionTask, runtime: dict[str, Any], progress: Callable[[int], None] | None,
               log: Callable[[str], None] | None, language_cb: Callable[[str, float], None] | None,
               stack: ExitStack) -> None:
    from app.i18n import _, plain
    from . import transcriber as t
    from .paths import audio_input_guard, track_audio_readers

    require_unpublished(task.run_id)
    track_audio_readers(stack)
    stack.callback(media_audio.drop_decoded_copies)
    token = media_audio.job_cancelled.set(lambda: task.cancelled)
    stack.callback(media_audio.job_cancelled.reset, token)
    guard = audio_input_guard(task.file_path, require_stamp=True)
    before = t._source_before_processing(task)
    t._check_processed_source(task, before)
    try:
        paths, digest, frames = _split(task, stack)
    except media_audio.AudioPreparationCancelled:
        return
    guard()
    key = [os.path.abspath(task.file_path), task.audio_track, digest, task.clip_start, task.clip_end,
           task.language, task.languages, task.whisper_task, task.implicit_language, t._current_backend_and_model(),
           task_settings.model_selection(t.config), task_settings.snapshot(t.config), task.retry_output_id]
    folder = _checkpoint.partials_dir() / "channels" / hashlib.sha256(_encode(key)).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)
    inputs = [audio_input_guard(str(path), require_stamp=True) for path in paths]
    sides = [Side(folder, index) for index in range(2)]
    labels = [plain(_("Left")), plain(_("Right"))]
    merged: list[dict] = []
    languages = []
    # A draft indexed from zero twice would make the right overwrite the left.
    stack.callback(setattr, task, "cue_cb", task.cue_cb)
    stack.callback(setattr, task, "_prepared_audio", None)
    stack.callback(setattr, task, "_check_post_audio", None)
    task.cue_cb = None

    def saved(ready: bool) -> None:
        task.channel_saved = ready
        if task.channel_saved_cb:
            task.channel_saved_cb(ready)

    for index, (side, path) in enumerate(zip(sides, paths)):
        guard()
        if task.cancelled:
            return
        task._prepared_audio = str(path)
        task._check_post_audio = side.check = inputs[index]
        inputs[index]()
        task._audio_end = frames / 16000
        task._input_duration = frames / 16000
        task.empty_hint = ""
        task.detected_language = ""

        def report(percent: int, start: int = index * 50) -> None:
            if progress:
                progress(min(99, start + percent // 2))

        try:
            if not side.path.exists():
                t._whisper_pass(task, runtime, "faster_whisper", report, log, None, side=side)
            if task.cancelled:
                return
            guard()
            inputs[index]()
            result = side.read()
            side.pending = []
        finally:
            # A first-side prefix is not resumable. Give it an independent,
            # readable home before retry can replace the private partial.
            side.keep_prefix(task)
        if index == 0:
            saved(True)
        rows, language, probability = result["rows"], result["language"], result["probability"]
        if rows:
            languages.append((language, probability))
            for row in rows:
                row["speaker"] = labels[index]
            t._review_script(task, rows, log, "faster_whisper")
            t._run_post_pipeline(task, rows, language, log, native_speakers=True)
            t._enforce_audio_end(task, rows, log_cb=log)
            merged.extend(dict(row, speaker=labels[index], _channel=index) for row in rows)
        report(100)
    if task.cancelled:
        return
    # Python's stable sort retains left before right on ties, even for identical words.
    merged.sort(key=lambda row: row["start"])
    task.has_speaker_labels = bool(merged)
    task.speaker_labels_missing = False
    task.detected_language, task.language_probability = languages[0] if languages else ("", 0.0)
    if language_cb and task.detected_language:
        language_cb(task.detected_language, task.language_probability)
    guard()
    t._clue_phase(task, "worker.output")
    if task.cancelled:
        return
    # A crash can land between installing a file and recording its digest.
    # In either case startup must withhold automatic replay of this attempt.
    saved(False)
    receipt = stack.enter_context(_receipt(task.run_id).open("xb"))
    receipt.write(_encode(task.run_id) + b"\n")
    _checkpoint._strict_sync(receipt)

    def record(path: str, checksum: bytes) -> None:
        receipt.write(_encode([path, checksum.hex()]) + b"\n")
        _checkpoint._strict_sync(receipt)

    written = t._write_task_outputs(
        task, t._task_output_base(task), merged, task.file_path, task.output_formats,
        lang=t._task_output_lang(task, task.detected_language), speaker_count=len(languages),
        audio_end=frames / 16000, log_cb=log, channel_receipt=record,
    )
    task.output_paths = written
    t._note_no_speech(task, merged, log)
    t._record_transcript_stats(task, merged)
    if written and not getattr(written, "failure", None):
        for side in sides:
            side.retire()
        try:
            folder.rmdir()
        except OSError:
            pass
    if progress:
        progress(100)
