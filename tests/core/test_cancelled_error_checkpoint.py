"""Cancellation racing a decoder error must not lose accepted resume work."""
import io
import json
import os
import sys
from types import SimpleNamespace

import pytest

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


def prepare(case, monkeypatch, resume):
    task = output_task(case)
    prior = [{"start": 0.0, "end": 1.0, "text": "prior"}] if resume else []
    if resume:
        tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None)
    # The error must save work accepted since the last periodic write.
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 100000)
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SECONDS", float("inf"))
    sentinel = case.audio.with_suffix(".srt")
    sentinel.write_bytes(b"previous completed output")
    return task, prior, sentinel


def checkpoint(task):
    return cp.load_checkpoint(task.file_path)


def assert_prefix(case, task, prior, sentinel):
    saved = checkpoint(task)
    assert saved is not None, "Accepted work must have a resumable checkpoint"
    assert [row["text"] for row in saved["segments"]] == [row["text"] for row in prior] + ["valid"]
    assert saved["last_end_time"] == 1.5
    assert saved["transcription_completed"] is False
    assert sentinel.read_bytes() == b"previous completed output"
    assert not task.output_paths and case.writes == []


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("kind", ["timing", "decoder"])
@pytest.mark.parametrize("cancel", [False, True])
def test_error_keeps_latest_prefix_even_when_cancel_races(endpoint_case, monkeypatch, resume, kind, cancel):
    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume)
    offset = 1.0 if resume else 0.0
    real_keep = tr._keep_timing_recovery

    def keep_then_cancel(*args, **kwargs):
        path = real_keep(*args, **kwargs)
        task.cancelled = cancel
        return path

    monkeypatch.setattr(tr, "_keep_timing_recovery", keep_then_cancel)

    def decoded():
        yield Segment(1.1 - offset, 1.5 - offset, "valid", [])
        if kind == "decoder":
            task.cancelled = cancel
            raise RuntimeError("synthetic decoder error after accepted text")
        yield Segment(2.6 - offset, 2.5 - offset, "invalid", [])

    install_model(monkeypatch, decoded(), duration=endpoint_case.duration - offset)
    expected = tr._TimingBoundsError if kind == "timing" else RuntimeError
    with pytest.raises(expected):
        (tr.resume_transcription if resume else tr.transcribe)(task)
    assert task.cancelled is cancel
    assert_prefix(endpoint_case, task, prior, sentinel)
    if kind == "timing":
        records = [json.loads(path.read_text(encoding="utf-8"))
                   for path in cp.partials_dir().glob("*.timing-recovery.json")]
        assert any(row["segments"][-1]["text"] == "invalid" for row in records)


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
def test_ordinary_cancel_still_saves_the_same_prefix(endpoint_case, monkeypatch, resume):
    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume)
    offset = 1.0 if resume else 0.0

    def decoded():
        yield Segment(1.1 - offset, 1.5 - offset, "valid", [])
        task.cancelled = True
        yield Segment(2.0 - offset, 2.2 - offset, "not accepted", [])

    install_model(monkeypatch, decoded(), duration=endpoint_case.duration - offset)
    (tr.resume_transcription if resume else tr.transcribe)(task)
    assert_prefix(endpoint_case, task, prior, sentinel)


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("all_full", [False, True])
def test_failed_error_checkpoint_is_reported_without_replacing_old_work(endpoint_case, monkeypatch, resume, all_full):
    from core import convert

    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume)
    before = cp.checkpoint_path(task.file_path).read_bytes() if resume else None
    offset = 1.0 if resume else 0.0
    logs = []

    def decoded():
        yield Segment(1.1 - offset, 1.5 - offset, "valid", [])
        task.cancelled = True
        raise RuntimeError("synthetic decoder error after accepted text")

    def refuse_write(*args, **kwargs):
        raise OSError("synthetic checkpoint storage refusal")

    install_model(monkeypatch, decoded(), duration=endpoint_case.duration - offset)
    monkeypatch.setattr(cp, "write_checkpoint", refuse_write)
    if all_full:
        monkeypatch.setattr(convert, "_publish_new_output", refuse_write)
    with pytest.raises(RuntimeError, match="synthetic decoder error"):
        (tr.resume_transcription if resume else tr.transcribe)(task, log_cb=logs.append)
    assert task.checkpoint_failures == 1
    assert any("could not write partial checkpoint" in line for line in logs)
    if resume:
        assert cp.checkpoint_path(task.file_path).read_bytes() == before
    else:
        assert checkpoint(task) is None
    assert sentinel.read_bytes() == b"previous completed output"
    partial = sentinel.with_suffix(".partial.srt")
    if all_full:
        assert not task.output_paths and endpoint_case.writes == []
        assert not partial.exists() and not task._finished_copy
        assert any("could not save the partial subtitles" in line for line in logs)
    else:
        assert endpoint_case.writes == []
        assert task.output_paths == [str(partial)]
        assert task.output_paths.by_format == {"partial_srt": str(partial)}
        cues = partial.read_text(encoding="utf-8").strip().split("\n\n")
        assert [cue.splitlines()[-1] for cue in cues] == [row["text"] for row in prior] + ["valid"]
        assert "00:00:01,100 --> 00:00:01,500" in cues[-1]


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("message", ["bad allocation", "could not create a memory object"])
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("batched", [False, True])
def test_cpu_allocation_failure_can_resume_accepted_segments(endpoint_case, monkeypatch, resume, batched, message):
    from app.app import App
    from app.services import transcription_service as ts
    from app.widgets.tabs import button_states_for_status
    from core import worker
    from tests.core.test_worker_lifecycle_c251b import _app

    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume)
    offset = 1.0 if resume else 0.0

    def decoded():
        yield Segment(1.1 - offset, 1.5 - offset, "valid", [])
        raise RuntimeError(message)

    install_model(monkeypatch, decoded(), duration=endpoint_case.duration - offset)
    model = tr.MODEL
    if batched:
        monkeypatch.setitem(tr.config, "vad_filter", True)
        if resume:  # Checkpoint the same options the decoder is about to use.
            tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None)
        monkeypatch.setattr(tr, "PIPELINE", model)
        monkeypatch.setattr(tr, "MODEL", SimpleNamespace())

    events = []
    monkeypatch.setattr(worker, "emit", lambda name, **event: events.append({"event": name, **event}))
    with pytest.raises(RuntimeError, match=message) as failure:
        (tr.resume_transcription if resume else tr.transcribe)(task)
    assert_prefix(endpoint_case, task, prior, sentinel)
    worker._report_error(failure.value, task)
    assert events[0]["message"].startswith(worker.OUT_OF_MEMORY_NOTE)
    assert events[0]["resume_checkpoint_id"] == task.resume_checkpoint_id

    app = _app()
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    task.status = "running"
    slot = {"id": 1, "token": "test", "process": None, "task": task, "ready": True}
    app.workers.append(slot)
    app.worker_events.put({"_worker_id": 1, "_token": "test", **events[0]})
    service.poll()
    assert task.status == "error"
    assert "Not enough memory" in task.error_reason
    assert button_states_for_status(task.status, App._task_has_checkpoint(app, task))["resume"]

    queued = []
    app.queue = queued
    app._active_dup_in_queue = lambda _: False
    app._task_has_checkpoint = lambda item: App._task_has_checkpoint(app, item)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    App.resume_task(app, task)
    assert queued[0].resume
    assert queued[0].resume_from_checkpoint == task.resume_checkpoint_id
    if batched:
        monkeypatch.setattr(tr, "PIPELINE", None)
    install_model(monkeypatch, [Segment(0.1, 0.6, "recovered", [])], duration=0.988)
    assert tr.resume_transcription(queued[0])
    assert [row["text"] for row in endpoint_case.writes[-1]] == [
        row["text"] for row in prior
    ] + ["valid", "recovered"]
    assert sentinel.read_bytes() == b"previous completed output"


def test_earlier_checkpoint_does_not_enable_resume_for_a_new_failure(endpoint_case, monkeypatch):
    from core import worker

    previous, _, _ = prepare(endpoint_case, monkeypatch, resume=True)
    current = output_task(endpoint_case)
    events = []
    monkeypatch.setattr(worker, "emit", lambda name, **event: events.append(event))
    worker._report_error(MemoryError(), current)
    assert cp.has_checkpoint(previous.file_path)
    assert "resume_checkpoint_id" not in events[0]
    assert events[0]["message"].startswith(worker.OUT_OF_MEMORY_NOTE)


def test_failed_resume_cannot_read_another_attempts_checkpoint(endpoint_case, monkeypatch):
    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume=True)
    # A successful checkpoint write grants only the specific resume it saved.
    queued = output_task(endpoint_case)
    queued.resume_from_checkpoint = getattr(task, "resume_checkpoint_id", "1" * 32)
    replacement = output_task(endpoint_case)
    tr._write_periodic_checkpoint(replacement, prior, 1.0, "en", 0.9, None)
    path = cp.checkpoint_path(queued.file_path)
    saved = path.read_bytes()

    def resume_wrong_media(*args):
        pytest.fail("the replaced checkpoint reached decoding")

    monkeypatch.setattr(tr, "_prepare_task_input", resume_wrong_media)
    assert tr.resume_transcription(queued) is False
    assert path.read_bytes() == saved
    assert sentinel.read_bytes() == b"previous completed output"


def test_selected_checkpoint_rejects_a_different_source_path(endpoint_case, monkeypatch):
    task, _, _ = prepare(endpoint_case, monkeypatch, resume=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    other = endpoint_case.audio.with_name("other.wav")
    other.write_bytes(b"another source")
    path = cp.checkpoint_path(task.file_path)
    payload = checkpoint(task)
    stat = other.stat()
    payload.update(source_path=str(other), source_size=stat.st_size, source_mtime=stat.st_mtime)
    original = json.dumps(payload).encode()
    path.write_bytes(original)

    def reject_foreign_input(*args):
        pytest.fail("a checkpoint for another source reached decoding")

    monkeypatch.setattr(tr, "_prepare_task_input", reject_foreign_input)
    assert tr.resume_transcription(task) is False
    assert path.read_bytes() == original


@pytest.mark.parametrize("when", ["before_resume", "during_preparation", "during_slice", "crash_resume",
                                  "repair_preparation", "repair_slice", "repair_digest_preparation",
                                  "repair_inplace_preparation"])
def test_selected_checkpoint_rejects_replacement_with_same_size_and_mtime(endpoint_case, monkeypatch, when):
    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    source = endpoint_case.audio
    if not when.startswith("repair_"):
        # These four cases require a volume with persistent file IDs.
        # The system temp folder can be a different mount from home.
        monkeypatch.setattr(cp, "keeps_file_identity", lambda path: True)
    if when.startswith("repair_"):
        repair = cp.partials_dir() / "repaired-audio-1-abcdefgh.wav"
        repair.write_bytes(source.read_bytes())
        task.repair_name = repair.name
        task.repair_identity = tr.media_audio.repair_identity(repair)
        if when in ("repair_digest_preparation", "repair_inplace_preparation"):
            task.repair_digest = tr.media_audio.recording_digest(repair)
            assert task.repair_digest
        tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None)
        source = repair
    if when != "crash_resume":
        task.resume_from_checkpoint = task.resume_checkpoint_id
    stat = source.stat()
    replacement = source.with_name("replacement.wav")
    replacement.write_bytes(source.read_bytes()[:-1] + b"x")
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    path = cp.checkpoint_path(task.file_path)
    original = path.read_bytes()

    def replace_source():
        if when == "repair_inplace_preparation":
            source.write_bytes(replacement.read_bytes())
            os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            assert tr.media_audio.repair_identity(source) == task.repair_identity
            return
        replacement.replace(source)
        assert source.stat().st_mtime_ns == stat.st_mtime_ns
        assert source.stat().st_ino != stat.st_ino

    def decoded():
        pytest.fail("replacement source reached decoding")
        yield

    if when.endswith("preparation"):
        prepare_input = tr._prepare_task_input

        def prepare_replacement(*args):
            replace_source()
            return prepare_input(*args)

        monkeypatch.setattr(tr, "_prepare_task_input", prepare_replacement)
    elif when.endswith("slice"):
        slice_audio = tr._slice_audio_from

        def slice_replacement(*args):
            replace_source()
            return slice_audio(*args)

        monkeypatch.setattr(tr, "_slice_audio_from", slice_replacement)
    else:
        replace_source()
    install_model(monkeypatch, decoded(), duration=endpoint_case.duration - 1.0)
    assert tr.resume_transcription(task) is False
    if when == "crash_resume":
        (kept,) = path.parent.glob(f"{path.name}.unverified-*")
        assert kept.read_bytes() == original
        assert not path.exists()
    else:
        assert path.read_bytes() == original
    assert not endpoint_case.audio.with_name("tail.wav").exists()
    assert not endpoint_case.writes


def test_checkpoint_survives_a_renumbered_share(endpoint_case, monkeypatch):
    task, _, _ = prepare(endpoint_case, monkeypatch, resume=True)
    saved = checkpoint(task)
    source = endpoint_case.audio
    old = source.stat()
    other = source.with_name("restored.wav")
    other.write_bytes(source.read_bytes())
    os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
    other.replace(source)
    assert source.stat().st_ino != old.st_ino
    monkeypatch.setattr(cp, "keeps_file_identity", lambda path: False)
    assert cp.matching_resume_source(saved, task.file_path) is not None
    source.write_bytes(b"shorter")
    assert cp.matching_resume_source(saved, task.file_path) is None


@pytest.mark.usefixtures("tail_only_decoder")
def test_same_repair_still_resumes(endpoint_case, monkeypatch):
    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    repair = cp.partials_dir() / "repaired-audio-1-abcdefgh.wav"
    repair.write_bytes(endpoint_case.audio.read_bytes())
    task.repair_name = repair.name
    task.repair_identity = tr.media_audio.repair_identity(repair)
    task.repair_digest = tr.media_audio.recording_digest(repair)
    tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    install_model(monkeypatch, [Segment(.1, .5, "می‌شود", [])], duration=1.488)
    assert tr.resume_transcription(task)
    assert [row["text"] for row in endpoint_case.writes[-1]] == ["prior", "می‌شود"]


@pytest.mark.parametrize("change", ["model", "language", "range", "track", "repair", "task"])
def test_selected_checkpoint_rejects_different_settings(endpoint_case, monkeypatch, change):
    task, _, sentinel = prepare(endpoint_case, monkeypatch, resume=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    if change == "model":
        backend, model = tr._current_backend_and_model()
        monkeypatch.setattr(tr, "_current_backend_and_model", lambda: (backend, model + "-changed"))
    elif change == "language":
        task.language = "fa"
    elif change == "range":
        task.clip_start = 0.2
    elif change == "track":
        task.audio_track = 2
    elif change == "repair":
        task.repair_name = "other.wav"
    else:
        task.whisper_task = "translate"
    path = cp.checkpoint_path(task.file_path)
    original = path.read_bytes()
    assert tr.resume_transcription(task) is False
    assert path.read_bytes() == original
    assert sentinel.read_bytes() == b"previous completed output"


def test_worker_rejects_stale_selected_checkpoint_without_starting_fresh(
    endpoint_case, monkeypatch, capsys,
):
    from app.services.transcription_service import transcribe_command
    from core import worker

    task, prior, sentinel = prepare(endpoint_case, monkeypatch, resume=True)
    task.resume = True
    task.resume_from_checkpoint = task.resume_checkpoint_id
    tr._write_periodic_checkpoint(output_task(endpoint_case), prior, 1.0, "en", 0.9, None)
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)

    def unexpected_fresh_run(*args, **kwargs):
        pytest.fail("a rejected failed-job resume must never launch a fresh transcription")

    monkeypatch.setattr(worker, "transcribe", unexpected_fresh_run)
    monkeypatch.setattr(sys, "stdin", io.StringIO(
        json.dumps(transcribe_command(task)) + '\n{"action": "shutdown"}\n',
    ))
    worker.main()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    errors = [event for event in events if event["event"] == "error"]
    assert len(errors) == 1
    assert "Choose Re-run" in errors[0]["message"]
    assert "diag" not in errors[0]
    assert "resume_checkpoint_id" not in errors[0]
    assert sentinel.read_bytes() == b"previous completed output"


@pytest.mark.parametrize("relocated", [False, True])
def test_selected_resume_keeps_existing_fixed_name_exports(endpoint_case, monkeypatch, relocated):
    from pathlib import Path
    from core.task import relocate_task
    from core.writers import smtv_docx_writer

    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None, transcription_completed=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    task.output_formats = ["smtv_docx"]
    base = str(endpoint_case.audio.with_suffix(""))
    fixed = Path(tr._smtv_output_path(base, "en"))
    fixed.write_bytes(b"newer export")
    monkeypatch.setattr(smtv_docx_writer, "write_bytes", lambda *args, **kwargs: b"resumed export")
    if relocated:
        task = relocate_task(task, str(endpoint_case.audio))
        task.output_paths = tr._write_task_outputs(
            task, base, prior, task.file_path, task.output_formats, lang="en",
        )
    else:
        assert tr.resume_transcription(task)
    assert fixed.read_bytes() == b"newer export"
    assert Path(task.output_paths[0]).read_bytes() == b"resumed export"


def test_selected_resume_uses_the_exact_fixed_name_when_it_is_free(endpoint_case, monkeypatch):
    # The transcription team finds this export by its exact name; a resumed failed job
    # must not rename it when no other attempt published that file.
    from pathlib import Path
    from core.writers import smtv_docx_writer

    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None, transcription_completed=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    task.output_formats = ["smtv_docx"]
    fixed = Path(tr._smtv_output_path(str(endpoint_case.audio.with_suffix("")), "en"))
    assert not fixed.exists()
    monkeypatch.setattr(smtv_docx_writer, "write_bytes", lambda *args, **kwargs: b"resumed export")
    assert tr.resume_transcription(task)
    assert [Path(p) for p in task.output_paths] == [fixed]
    assert fixed.read_bytes() == b"resumed export"


def test_selected_resume_keeps_fixed_name_export_published_during_write(endpoint_case, monkeypatch):
    from pathlib import Path
    from core.writers import smtv_docx_writer

    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None, transcription_completed=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    task.output_formats = ["smtv_docx"]
    fixed = Path(tr._smtv_output_path(str(endpoint_case.audio.with_suffix("")), "en"))
    assert not fixed.exists()

    def render(*args, **kwargs):
        fixed.write_bytes(b"newer export")
        return b"resumed export"

    monkeypatch.setattr(smtv_docx_writer, "write_bytes", render)
    assert tr.resume_transcription(task)
    assert fixed.read_bytes() == b"newer export"
    assert Path(task.output_paths[0]).read_bytes() == b"resumed export"


def test_relocated_run_keeps_the_replacement_paths_earlier_checkpoint(endpoint_case, monkeypatch):
    from core.task import TranscriptionTask, relocate_task

    task, _, _ = prepare(endpoint_case, monkeypatch, resume=True)
    saved = cp.checkpoint_path(task.file_path)
    before = saved.read_bytes()
    old = TranscriptionTask(str(endpoint_case.audio.with_name("missing.wav")))
    fresh = relocate_task(old, task.file_path)
    tr._protect_existing_checkpoint(fresh, None)
    assert not saved.exists()
    assert any(p.read_bytes() == before for p in saved.parent.glob(f"{saved.name}.unverified-*"))


def test_relocated_run_keeps_the_replacement_paths_standalone_partial(endpoint_case, monkeypatch):
    from core.task import TranscriptionTask, relocate_task

    task, _, _ = prepare(endpoint_case, monkeypatch, resume=False)
    earlier = endpoint_case.audio.with_suffix(".partial.srt")
    earlier.write_bytes(b"earlier partial subtitle")
    fresh = relocate_task(TranscriptionTask("missing.wav"), task.file_path)

    tr._save_partial_subtitles(fresh, [{"start": 0.0, "end": 1.0, "text": "relocated text"}], None)

    assert earlier.read_bytes() == b"earlier partial subtitle"
    saved = [p for p in earlier.parent.glob("*.partial.srt") if p != earlier]
    assert len(saved) == 1
    assert "relocated text" in saved[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("bulk", [False, True])
def test_queue_resume_of_a_relocated_run_keeps_earlier_partial(endpoint_case, monkeypatch, bulk):
    from app.app import App
    from core.task import TranscriptionTask, relocate_task

    source, _, _ = prepare(endpoint_case, monkeypatch, resume=False)
    prior = endpoint_case.audio.with_suffix(".partial.srt")
    prior.write_bytes(b"earlier partial subtitle")
    failed = relocate_task(TranscriptionTask("missing.wav"), source.file_path)
    failed.status = "error"
    failed.output_formats = ["srt"]
    failed.resume_checkpoint_id = "a" * 32
    app = SimpleNamespace(queue=[], transcription_service=SimpleNamespace(ensure_worker_ready=lambda _: True),
                          _task_has_checkpoint=lambda _: True, _active_dup_in_queue=lambda _: False,
                          refresh=lambda: None)

    if bulk:
        App._bulk_resume(app, [failed])
    else:
        App.resume_task(app, failed)
    resumed, = app.queue
    tr._save_partial_subtitles(resumed, [{"start": 0.0, "end": 1.0, "text": "resumed text"}], None)

    assert prior.read_bytes() == b"earlier partial subtitle"
    assert resumed.resume_from_checkpoint == failed.resume_checkpoint_id
    assert resumed.output_formats == failed.output_formats


@pytest.mark.parametrize("completed", [False, True])
def test_relocated_run_cannot_replace_or_clear_a_concurrent_checkpoint(endpoint_case, monkeypatch, completed):
    from core.task import TranscriptionTask, relocate_task

    task, prior, _ = prepare(endpoint_case, monkeypatch, resume=True)
    fresh = relocate_task(TranscriptionTask("missing.wav"), task.file_path)
    tr._protect_existing_checkpoint(fresh, None)
    tr._write_periodic_checkpoint(task, prior, 1.0, "en", 0.9, None)
    saved = cp.checkpoint_path(task.file_path)
    before = saved.read_bytes()

    if completed:
        tr._clear_finished_checkpoint(fresh)
    else:
        tr._write_periodic_checkpoint(
            fresh, [{"start": 0.0, "end": 0.5, "text": "relocated"}], 0.5, "en", 0.9, None,
        )

    assert saved.read_bytes() == before


@pytest.mark.usefixtures("tail_only_decoder")
def test_selected_resume_keeps_checkpoint_published_during_decode(endpoint_case, monkeypatch):
    task, _, sentinel = prepare(endpoint_case, monkeypatch, resume=True)
    task.resume_from_checkpoint = task.resume_checkpoint_id
    path = cp.checkpoint_path(task.file_path)
    replacement = []

    def decode():
        other = output_task(endpoint_case)
        tr._write_periodic_checkpoint(
            other, [{"start": 0.0, "end": 0.5, "text": "other run"}], 0.5, "en", 0.9, None,
        )
        replacement.append(path.read_bytes())
        yield Segment(0.1, 0.6, "selected tail", [])

    install_model(monkeypatch, decode(), duration=1.488)
    assert tr.resume_transcription(task)
    assert path.exists() and path.read_bytes() == replacement[0]
    assert [row["text"] for row in endpoint_case.writes[-1]] == ["prior", "selected tail"]
    assert sentinel.read_bytes() == b"previous completed output"


def test_nemotron_wraps_the_original_failure_and_preserves_finished_text(endpoint_case, monkeypatch):
    from core import failure_clue, worker
    from core.backends.base import PartialResultError
    from tests.core.test_nvidia_asr_recipe import SR, _ready_backend

    case = endpoint_case
    backend = _ready_backend(monkeypatch, [(0.0, 2.0)], [(0, SR), (SR, 2 * SR)])
    results = iter(["متن"])

    def decode(_audio):
        try:
            return next(results)
        except StopIteration:
            raise MemoryError() from None

    backend._runner = decode
    task = output_task(case)
    with pytest.raises(PartialResultError) as error:
        tr._transcribe_via_alt_backend("nvidia_asr", task, None, None, None, backend=backend)
    assert isinstance(error.value.__cause__, PartialResultError)
    assert failure_clue.worker_clue(error.value, task)["exception_family"] == "MemoryError"
    assert worker._job_error_message(error.value).startswith(worker.OUT_OF_MEMORY_NOTE)
    assert "متن" in case.audio.with_suffix(".partial.srt").read_text(encoding="utf8")
    assert not cp.has_checkpoint(task.file_path)


@pytest.mark.parametrize("accept", [False, True])
@pytest.mark.parametrize("older_interrupted", [False, True])
def test_failed_job_resume_offer_survives_reopening_history(
    endpoint_case, monkeypatch, tmp_path, accept, older_interrupted,
):
    from app import app as app_module
    from app.services import transcription_service as ts
    from core.history import HistoryDB
    from tests.core.test_worker_lifecycle_c251b import _app

    task, _, _ = prepare(endpoint_case, monkeypatch, resume=True)
    history_path = tmp_path / "history.db"
    history = HistoryDB(history_path)
    if older_interrupted:
        history.insert_transcription(task.file_path)
        assert history.mark_interrupted() == 1
    task.status = "running"
    task.history_id = history.insert_transcription(task.file_path)
    app = _app(history=history)
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    app.workers.append({"id": 1, "token": "test", "process": None, "task": task, "ready": True})
    app.worker_events.put({"event": "error", "_worker_id": 1, "_token": "test",
                           "message": "Not enough memory",
                           "resume_checkpoint_id": task.resume_checkpoint_id})
    service.poll()
    history.close()

    reopened = HistoryDB(history_path)
    try:
        new_app = _app(history=reopened, _when_worker_ready=lambda enqueue, **kw: enqueue(),
                       _active_dup_in_queue=lambda _: False)
        monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *a, **kw: accept)
        app_module.App._maybe_offer_crash_resume(new_app)
        assert [t.resume for t in new_app.queue] == ([True] if accept else [])
        assert [t.resume_from_checkpoint for t in new_app.queue] == (
            [task.resume_checkpoint_id] if accept else []
        )
        assert reopened.list_transcriptions()[0]["status"] == "error"
        assert bool(reopened.list_resumable_transcription_failures()) is accept
        assert cp.has_checkpoint(task.file_path)
    finally:
        reopened.close()
