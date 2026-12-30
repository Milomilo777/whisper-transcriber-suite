from __future__ import annotations

import os
import threading
import uuid
from typing import Any, Callable

NO_SPEECH_NOTE = "No speech recognised (check the audio track, or the file may be music only)"
RESUME_REFUSED = ("The saved checkpoint could not be resumed with these settings. "
                  "Choose Re-run to start again.")


class TranscriptionTask:
    _gpu_batch_limit: int | None = None

    def __init__(self, file_path: str) -> None:
        self.file_path: str = file_path
        self.queue_file_id: tuple[int, int] | None = None
        self.live_marks: list[float] = []
        self.source_identity: tuple[int, int, int] | None = None
        self.source_digest: str = ""
        self.export_digest: str | None = None
        # What a change is compared with: the content when only times moved, the beginning when it grew.
        self.source_sample: str = ""
        self.source_head: str = ""
        self.audio_track: int | None = None
        self.separate_channels = False
        self.channel_saved = False
        self.channel_saved_cb: Callable[[bool], None] | None = None
        # core.media_audio.check_audio()'s answer from the moment the file was added.
        self.audio_check: tuple[str, list[Any]] | None = None
        self.repair_name: str | None = None
        self.repair_identity: tuple[int, int, int] | None = None
        self.repair_digest: str = ""
        self.can_repair_audio: bool = False
        self._prepared_audio: str | None = None
        # Seconds of silence put before a late audio track, on the media's timeline.
        self._audio_delay: float = 0.0
        self._check_post_audio: Callable[[], None] | None = None
        self.status: str = "waiting"
        self.progress: int = 0
        self.start_time: float | None = None
        # Independent of protocol ids, file names and hardware; renewed at dispatch.
        try:
            self.run_id: str = uuid.uuid4().hex[:16]
        except Exception:  # An optional identifier must never prevent a job.
            self.run_id = ""
        self._telemetry_recovery: str = "none"
        self._telemetry_stage: str = "other"
        self._telemetry_source_change: str | None = None
        self._telemetry_input_origin: str | None = None
        self._telemetry_empty_reason: str | None = None
        self._telemetry_stop_reason: str = "other"
        self._telemetry_settings: dict[str, Any] | None = None
        self._telemetry_gpu_vendor: str = "unknown"
        self._failure_compute_type: str | None = None
        self._input_duration: float | None = None
        # Called once with the seconds that will be decoded, before the decoder starts.
        self.audio_length_cb: Callable[[float], None] | None = None
        # First accepted line index and (source start, source end, text).
        self.cue_cb: Callable[[int, list[tuple[float, float, str]]], None] | None = None
        # Sample-derived end on the source timeline; format duration is only
        # a progress estimate and must not truncate the decoder's audio.
        self._audio_end: float | None = None
        # The recovery copy of finished text that no checkpoint holds.
        self._finished_copy: str = ""
        self.speaker_preview: tuple[str, os.stat_result, bytes] | None = None
        # Told the path of that copy, and "" once it is gone.
        self.kept_text_cb: Callable[[str], None] | None = None
        # The app's side: the path the worker told, named when the job fails.
        self.kept_text: str = ""
        # Frozen wall-clock for a terminal task. Set once by the
        # service / app cancel path when the task transitions to
        # finished / cancelled / error. Without this the Elapsed
        # column in the Queue tab kept ticking after the worker
        # had already returned, so the user never saw "this file
        # took 1m 22s" — they only saw a number that kept growing
        # while their attention had moved on.
        self.end_time: float | None = None
        self.paused: bool = False
        self.cancelled: bool = False
        self.cancel_save: Callable[[], bool] | None = None
        self._gpu_temperature_controller: Any = None
        # Phase 2a additions
        self.detected_language: str = ""
        self.language_probability: float = 0.0
        self.language: str | None = None
        self.implicit_language = False
        # Mixed-language audio (experimental): two Whisper codes. Each stretch
        # is then transcribed in whichever of the two it sounds like; None =
        # one language (``language``, or auto-detect).
        self.languages: tuple[str, str] | None = None
        # Phase 3a — primary key in core.history.HistoryDB.transcriptions
        self.history_id: int = 0
        self.waiting_history_id: int = 0
        # Desktop approval belongs to this queue entry, not to the next
        # worker that happens to be free. Never persist approval across runs.
        self.queue_selection: str = ""
        self.scribe_seconds = 0
        self.scribe_reconfirm: Callable[[int], bool] | None = None
        self.scribe_answer: int | None = None
        self.waiting_scribe = False
        self.scribe_consent = False  # One dispatch only, never serialized for recovery.
        # Session-only. Consume the private code on dispatch. Keep the computer name for the row.
        self.lan_code = ""
        self.lan_host = ""
        self.lan_epoch = 0
        self.lan_model = ""
        self.lan_address = ""
        self.lan_retry_local = False
        self.lan_waiting = False
        self.follows_model_picker = False
        self.waiting_model = ""
        self.sample_model = ""
        self.from_folder = False
        self.folder_source_key: tuple[int, int] | str | None = None
        self.media_seconds: float | None = None
        # Keep crash recovery available until dispatch commits a successor.
        self.resume_interrupted_ids: tuple[int, ...] = ()
        self.pending_failed_resume_id: int = 0
        # The failed or cancelled job whose Queue row this one took, while its saved progress is
        # still the newest: until dispatch, a Cancel or Remove brings that row back.
        self.replaced_task: TranscriptionTask | None = None
        self.published_checkpoint_id = ""
        self.publication_stamp: tuple[int, ...] | None = None
        # Correlation id for the JSON worker protocol (add-only field).
        # The parent stamps the same value on the ``transcribe`` command and
        # on every later cancel/pause/resume for this task, so the worker can
        # attribute a control to exactly one task instead of guessing "the
        # current one". Empty = no id (legacy behaviour). See
        # app.services.transcription_service.task_correlation_id and the
        # design notes in core/worker.py.
        self.task_id: str = ""
        # Resume-from-cancellation: when True the worker dispatches
        # ``resume_transcription`` instead of ``transcribe`` so the
        # partial checkpoint on disk is reused. Falls back to a fresh
        # transcribe automatically if the partial is stale (different
        # source mtime, changed model/config, etc.).
        self.resume: bool = False
        self.vocal_render = ""  # raw or the revision and digest of the full voice stem
        # A failed attempt offers only the checkpoint generation it can resume.
        self.resume_checkpoint_id: str = ""
        self.partial_model = ""
        self.resume_draft: tuple[int, list[tuple[float, float, str]]] | None = None
        self.resume_legacy_digest: str = ""
        self.resume_from_checkpoint: str = ""
        # An ordinary startup resume guards the offered file separately
        # from strict selected-receipt settings checks.
        self.resume_offer_token: str = ""
        # The part an earlier run saved, found when the file was added: (receipt, audio track, run).
        self.saved_part: tuple[str, int | None, str] | None = None
        # Progress observed before this run's first write (receipt or legacy digest).
        self.checkpoint_guard: tuple[str, bytes] | None = None
        self.keep_previous_checkpoint = False
        self.preserve_existing_run: bool = False
        self.checked_output_template: str | None = None
        # Consecutive failed checkpoint writes in this run (reset by a
        # success). Once it reaches core.transcriber's limit the periodic
        # writer stops retrying for the rest of the run.
        self.checkpoint_failures: int = 0
        # True once core.transcriber noted the source media's size and date
        # for this run's checkpoints (every run route does it at its start).
        self.identity_noted: bool = False
        # The decoder's full stat is separate from the selection on the wire.
        self.checkpoint_source_stat: os.stat_result | None = None
        self.run_source_sample: str = ""
        self.checkpoint_digest: str = ""
        self.checkpoint_reader: threading.Thread | None = None
        self.run_source_head: str = ""
        # Set by the app when this task was auto-spawned from a finished
        # download. Holds the originating VideoDownloadTask so the
        # Download row can mirror "transcribing" + progress and flip back
        # to "finished" when this task ends. Typed Any to keep core free
        # of an app-layer import.
        self.source_download: Any = None
        # Optional transcription time-slice (Transcribe-tab time range).
        # Wall-clock seconds into the source; both None = the whole file.
        # The span is pre-sliced to a temp WAV via ffmpeg and the results
        # are shifted back onto the original timeline — deliberately NOT
        # passed to faster-whisper as clip_timestamps, which decodes the
        # whole file and hung on multi-hour input (see core/transcriber.py).
        self.clip_start: float | None = None
        self.clip_end: float | None = None
        # Whisper task for THIS file: "transcribe" (default) or "translate"
        # (English text straight from the speech, core.translate_task). Sent to
        # the worker per task; recorded in the history row and the checkpoint.
        self.whisper_task: str = "transcribe"
        # Output formats for THIS task (srt/json/docx/pdf/...). Set at
        # dispatch from the live config so the long-lived worker writes the
        # formats the user currently has selected — its import-time
        # config snapshot would otherwise be stale (the docx-never-written
        # bug). None = fall back to the worker's config default.
        self.output_formats: list[str] | None = None
        # Snapshot of the per-task options (core.task_settings.PER_TASK_KEYS)
        # stamped at dispatch from the live app config and sent with the
        # command; the long-lived worker applies it for this task only, so a
        # setting changed after the worker started still reaches the next
        # task. A resumed task inherits its original snapshot. None = the
        # worker's own config applies (older parents, tools).
        self.task_settings: dict[str, Any] | None = None
        # The actual files written by the last (re)transcribe, as
        # reported by the worker in its "done" event. The UI uses these
        # for the history record + the "Last result" card instead of
        # re-deriving names from config (which missed docx/pdf and the
        # de-duped "name (1).srt" form). None until a run completes.
        self.output_paths: list[str] | None = None
        self.transcript_stamp: list[str] | None = None
        # This rerun has its own outputs and history row. This path identifies
        # the original JSON to compare after the new result is saved.
        self.comparison_source: str | None = None
        # True for the "Try it now" sample clip: when it finishes, the app opens
        # the transcript in the viewer instead of leaving the user in the queue.
        self.open_when_done: bool = False
        # Transcript stats computed by the worker from the in-memory
        # segments (word total; last segment end as the duration lower
        # bound) and carried back in its "done" event. The parent's
        # history/usage-stats path prefers these over re-parsing an
        # output file, which is impossible when the user's selected
        # formats include no machine-readable transcript (txt/docx/pdf
        # only) — that case used to record word_count=0.
        self.word_count: int = 0
        self.audio_duration: float = 0.0
        # True when a finished run recognised no speech at all; outputs
        # contain no speech, and the result card and history say so.
        self.no_speech: bool = False
        self.empty_hint = ""
        self.joined_unreadable = False
        # Local detection can fail while backend labels survive. The server
        # reports the failure and the desktop reports absent labels.
        self.has_speaker_labels: bool = False
        self.speaker_labels_failed: bool = False
        self.speaker_labels_missing: bool = False
        self.speaker_shortfall: tuple[int, int] | None = None
        # Stream pieces the site did not deliver for the downloaded recording: the
        # transcript has gaps there, and the result says so.
        self.missing_parts: int = 0
        # Finished, but History could not be written: only the result card and the files know it.
        self.not_in_history: bool = False
        # History id of the download that asked for this transcript (0: none), so a run
        # resumed or repeated later still answers that request.
        self.download_id: int = 0
        # Why this attempt ended the way it did (a salvaged crash, a hung
        # worker), stored in its history row; cleared at every dispatch.
        self.recovery_note: str = ""
        # Why a failed attempt failed, in the UI language, for the Queue's
        # line under the selected row; cleared at every dispatch too.
        self.error_reason: str = ""
        # Model name/slug the worker was running when this attempt failed.
        self.failed_model: str = ""
        self.failed_backend: str = ""
        # A smaller-model retry is a fresh run with an isolated output stem.
        self.retry_output_id: str = ""
        self.retry_model: tuple[str, str] | None = None
        self.retry_checkpoint_id: str = ""
        self.retry_checkpoint_owner: str = ""
        # Closed, best-effort usage-statistics clue for this attempt only.
        self.failure_clue: dict[str, str] | None = None
        # Class, allow-listed frames and message SHAPE of the failure (core.diagnostic); only offered, never auto-sent.
        self.failure_diag: dict[str, str] | None = None
        self._failure_site: str = "other"
        # Speed meter (core.speed_meter). ``live_*`` are the smoothed speed
        # (x real time) and time left while the decode runs, None until
        # there is enough data; carried on the worker's "progress" events.
        # The rest is the finished run's overall average and what it
        # covered, carried on "done" and stored in the history row.
        self.live_speed_x: float | None = None
        self.live_eta_s: float | None = None
        # What the window says while nothing moves any more; "" while the job moves.
        self.stall_text = ""
        self.speed_x: float = 0.0
        self.speed_audio_s: float = 0.0
        self.speed_seconds: float = 0.0
        self.speed_resumed: bool = False
        self.speed_model: str = ""
        self.speed_device: str = ""
        # False for engines that return all segments at once (no live speed;
        # the queue row says the speed comes at the end).
        self.speed_live: bool = True


def task_run_options(task: TranscriptionTask, *, dispatched: bool = False) -> dict[str, Any]:
    """The options of ``task`` that its history row keeps for a crash-resume.

    Only options specific to this file. Empty for a plain run.
    """
    out: dict[str, Any] = {}
    if getattr(task, "implicit_language", False):
        out["implicit_language"] = True
    if getattr(task, "preserve_existing_run", False):
        out["preserve_existing_run"] = True
    ordinal = getattr(task, "audio_track", None)
    if ordinal is not None:
        out["audio_track"] = ordinal
    if getattr(task, "separate_channels", False):
        out["separate_channels"] = True
    repair_name = getattr(task, "repair_name", None)
    if repair_name:
        out["repair_name"] = repair_name
    for key in ("clip_start", "clip_end"):
        value = getattr(task, key, None)
        if value is not None:
            out[key] = float(value)
    languages = getattr(task, "languages", None)
    if languages:
        out["languages"] = [str(code) for code in languages]
    if retry_output_id := getattr(task, "retry_output_id", ""):
        out["retry_output_id"] = retry_output_id
    if dispatched or retry_output_id or out.get("preserve_existing_run"):
        # A separate run can start with another job's partial at this path.
        # Keep attempt-specific facts together, apart from comparable options.
        from .task_settings import history_snapshot

        dispatch: dict[str, Any] = {
            "owner": getattr(task, "run_id", ""),
            "settings": history_snapshot(getattr(task, "task_settings", None) or {}),
        }
        if selected := getattr(task, "resume_from_checkpoint", ""):
            dispatch["selected"] = selected
        elif offer := getattr(task, "resume_offer_token", ""):
            dispatch["offer"] = offer
        if formats := getattr(task, "output_formats", None):
            dispatch["formats"] = list(formats)
        if inputs := input_identities(task):
            # Keep the existing run-options key and read old three-number stamps too.
            dispatch["source_identity"] = inputs["source_identity"] if inputs.keys() == {"source_identity"} else inputs
        if missing := getattr(task, "missing_parts", 0):
            dispatch["missing_parts"] = missing
        if download := getattr(task, "download_id", 0):
            dispatch["download_id"] = download
        if model := getattr(task, "retry_model", None):
            dispatch.update(
                retry_model=list(model),
                retry_checkpoint_id=task.retry_checkpoint_id,
                retry_checkpoint_owner=task.retry_checkpoint_owner,
            )
        if (marks := getattr(task, "live_marks", None)) and task.source_identity:
            from .live_sidecar import save_marks

            save_marks(task.source_identity, dispatch["owner"], task.file_path, marks)
        out["checkpoint_dispatch"] = dispatch
    source = getattr(task, "comparison_source", None)
    if source:
        from .task_settings import history_snapshot

        out["comparison_source"] = source
        out["comparison_formats"] = list(task.output_formats or ["json"])
        if task.task_settings is not None:
            out["comparison_settings"] = history_snapshot(task.task_settings)
    return out


def valid_retry_output_id(value: Any) -> str:
    """Validate the filename token accepted from worker commands and history."""
    if isinstance(value, str) and len(value) == 12 and all(c in "0123456789abcdef" for c in value):
        return value
    return ""


def task_output_stem(file_path: str, retry_output_id: Any = "") -> str:
    """Return the file's output stem, with the retry's isolated name when set."""
    base = os.path.splitext(file_path)[0]
    token = valid_retry_output_id(retry_output_id)
    return f"{base}.retry-{token}" if token else base


def apply_run_options(task: TranscriptionTask, options: Any) -> None:
    """Put the options of :func:`task_run_options` back on ``task``.

    ``options`` comes from a history row and may be missing, damaged or from a
    newer version: anything that is not a valid value is left out.
    """
    if not isinstance(options, dict):
        return
    from .media_audio import audio_ordinal

    task.implicit_language = options.get("implicit_language") is True
    task.audio_track = audio_ordinal(options.get("audio_track"))
    task.separate_channels = options.get("separate_channels") is True
    task.preserve_existing_run = options.get("preserve_existing_run") is True
    task.retry_output_id = valid_retry_output_id(options.get("retry_output_id"))
    repair_name = options.get("repair_name")
    if isinstance(repair_name, str) and repair_name:
        task.repair_name = repair_name
    for key in ("clip_start", "clip_end"):
        value = options.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value == value and 0 <= value < float("inf"):
            setattr(task, key, float(value))
    # An end at or before the start is no window (core.server's parse_clip rule):
    # keep the start and run to the end of the file.
    if task.clip_start is not None and task.clip_end is not None and task.clip_end <= task.clip_start:
        task.clip_end = None
    languages = options.get("languages")
    if (isinstance(languages, list) and len(languages) == 2
            and all(isinstance(code, str) and code for code in languages)):
        task.languages = (languages[0], languages[1])
    dispatch = options.get("checkpoint_dispatch")
    if isinstance(dispatch, dict):
        from .task_settings import history_snapshot
        from .writers import supported_formats

        settings = dispatch.get("settings")
        if isinstance(settings, dict):
            task.task_settings = history_snapshot(settings) or None
        formats = dispatch.get("formats")
        if isinstance(formats, list):
            supported = set(supported_formats())
            task.output_formats = [f for f in formats if isinstance(f, str) and f in supported] or None
        missing = dispatch.get("missing_parts")
        if type(missing) is int and missing > 0:
            task.missing_parts = missing
        download = dispatch.get("download_id")
        if type(download) is int and download > 0:
            task.download_id = download
        identity = dispatch.get("source_identity")
        restore_input_identities(task, identity if isinstance(identity, dict) else {"source_identity": identity})
    source = options.get("comparison_source")
    if isinstance(source, str) and "\x00" not in source and os.path.isabs(source):
        from .task_settings import history_snapshot
        from .writers import supported_formats

        task.comparison_source = source
        supported = set(supported_formats())
        formats = options.get("comparison_formats")
        task.output_formats = []
        if isinstance(formats, list):
            task.output_formats.extend(
                value for value in formats if isinstance(value, str) and value in supported
            )
        if "json" not in task.output_formats:
            task.output_formats.append("json")
        settings = options.get("comparison_settings")
        if isinstance(settings, dict):
            task.task_settings = history_snapshot(settings) or None

    if isinstance(dispatch, dict) and dispatch.get("source_identity") and task.source_identity:
        owner = dispatch.get("owner")
        if isinstance(owner, str) and owner:
            from .live_sidecar import load_marks

            task.live_marks = load_marks(task.source_identity, owner, task.file_path)


def cache_queue_identity(task: TranscriptionTask) -> None:
    """Recognize Finder aliases without filesystem calls on the dispatch timer."""
    from .paths import names_alias_unicode_forms

    if names_alias_unicode_forms():
        try:
            info = os.stat(task.file_path)
        except OSError:
            return
        if info.st_ino:
            task.queue_file_id = (info.st_dev, info.st_ino)


def input_identities(task: TranscriptionTask) -> dict[str, Any]:
    """Use the same observations for retries, crash recovery and worker dispatch."""
    result: dict[str, Any] = {}
    for name in ("source", "repair"):
        if stamp := getattr(task, name + "_identity", None):
            result[name + "_identity"] = list(stamp)
            for kind in ("_digest", "_sample"):
                if digest := getattr(task, name + kind, ""):
                    result[name + kind] = digest
    return result


def restore_input_identities(task: TranscriptionTask, inputs: dict[str, Any], *, strict: bool = False) -> None:
    for name in ("source", "repair"):
        key = name + "_identity"
        if key not in inputs:
            continue
        stamp = inputs[key]
        if not isinstance(stamp, list) or len(stamp) != 3 or not all(type(v) is int for v in stamp):
            if strict:
                raise ValueError("Invalid recording identity.")
            continue
        setattr(task, key, tuple(stamp))
        for kind in ("_digest", "_sample"):
            digest = inputs.get(name + kind)
            if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
                setattr(task, name + kind, digest)


def source_unchanged(task: TranscriptionTask, path: str | None = None, *,
                     quick: bool = False, refresh: bool = False) -> bool:
    """Recheck a recording selected before a model load or a queue wait."""
    expected = getattr(task, "source_identity", None)
    marked = bool(getattr(task, "live_marks", None))
    if expected is None:
        return not marked
    from pathlib import Path
    from .media_audio import content_sample, recording_changed, repair_identity, selected_digest

    try:
        source = Path(path or task.file_path)
        now = repair_identity(source)
        # A Live star names a moment in one particular take. Never refresh
        # its stamp to a same-size rewrite while the model was loading.
        if marked and now != expected:
            return False
        digest = getattr(task, "source_digest", "")
        # Old retry rows may lack a digest. Allow inspecting those rows,
        # but require a verifiable stamp at dispatch and worker startup.
        if recording_changed(source, expected, now, digest, quick=quick,
                             require_stamp=quick or refresh or path is not None):
            # Only the write time moved: the content decides. Tk leaves that to the worker.
            sample = getattr(task, "source_sample", "")
            if not (sample and now[2] and (now[0], now[2]) == (expected[0], expected[2])
                    and (quick or selected_digest(source, now, content_sample) == sample)):
                return False
        if refresh:
            task.source_identity = now
        return True
    except (FileNotFoundError, ValueError):
        return False
    except OSError:
        return not (marked or quick or refresh or path is not None)


def source_growing(task: TranscriptionTask) -> bool:
    """Whether the chosen recording is still being copied: longer than when it was chosen, with the same beginning."""
    from .paths import input_growing, input_stamp

    chosen = getattr(task, "source_identity", None)
    if not chosen:
        return False
    try:
        now = input_stamp(os.stat(task.file_path))
    except OSError:
        return False
    return input_growing((now[0], chosen[2], chosen[0], 0, 0), now, getattr(task, "source_head", ""), task.file_path)


def task_repair_path(task: TranscriptionTask) -> str | None:
    name = getattr(task, "repair_name", None)
    if not name:
        return None
    from ._checkpoint import partials_dir
    from .media_audio import repair_input

    path = repair_input(partials_dir(), name)
    return str(path) if path else None


def relocate_task(old_task: TranscriptionTask, new_path: str) -> TranscriptionTask:
    """Create a fresh task for ``new_path`` with ``old_task``'s transcription settings.

    The returned task has a new identity and never reuses ``old_task``'s
    checkpoint, history row, or repaired audio copy; ``old_task`` is left
    untouched.
    """
    if not new_path.strip() or "\x00" in new_path:
        raise ValueError("new_path must be a non-empty path")
    from . import task_settings

    fresh = TranscriptionTask(new_path)
    fresh.audio_track = old_task.audio_track
    fresh.separate_channels = old_task.separate_channels
    fresh.language = old_task.language
    fresh.implicit_language = getattr(old_task, "implicit_language", False)
    fresh.languages = old_task.languages
    fresh.clip_start = old_task.clip_start
    fresh.clip_end = old_task.clip_end
    fresh.whisper_task = old_task.whisper_task
    if old_task.output_formats is not None:
        fresh.output_formats = list(old_task.output_formats)
    task_settings.inherit(fresh, old_task)
    fresh.preserve_existing_run = True
    return fresh
