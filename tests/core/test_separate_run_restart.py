"""Restarting a separate run must keep its own progress and leave other runs alone."""
from __future__ import annotations

from pathlib import Path

import pytest

from app import app as app_module
from app.services import transcription_service as ts
from core import _checkpoint as cp, transcriber as tr
from core.history import HistoryDB
from core.task import TranscriptionTask, relocate_task
from tests.core.test_gpu_fallback_warning import _run_worker
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def _dispatch(monkeypatch, app):
    app.workers = [{"id": 1, "process": _Alive(), "ready": True, "task": None}]
    service = ts.TranscriptionService(app)
    sent = []
    monkeypatch.setattr(service, "_dispatch_command_async", lambda w, t, command: sent.append(command))
    service.dispatch_waiting()
    command, = sent
    row = app.history.list_transcriptions(limit=1)[0]
    assert row["run_options"]["checkpoint_dispatch"]["owner"] == command["run_id"]
    return command


def _after_restart(monkeypatch, history):
    assert history.mark_interrupted() == 1
    app = _app(history=history, _when_worker_ready=lambda enqueue, **kw: enqueue(),
               app_config={**tr.config, "output_formats": ["srt"]})
    monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *a, **kw: True)
    app_module.App._maybe_offer_crash_resume(app)
    return app


def test_interrupted_locate_does_not_export_another_runs_translation(
    endpoint_case, monkeypatch, tmp_path, capsys,
):
    source = str(endpoint_case.audio)
    earlier = output_task(endpoint_case)
    earlier.whisper_task = "translate"
    tr._write_periodic_checkpoint(
        earlier, [{"start": 0.0, "end": 1.0, "text": "old translation"}],
        1.0, "fr", 0.9, None, transcription_completed=True,
    )
    assert cp.has_resume_checkpoint(source, earlier.resume_checkpoint_id)
    path = cp.checkpoint_path(source)
    before = path.read_bytes()
    located = relocate_task(TranscriptionTask("missing.wav"), source)
    history = HistoryDB(tmp_path / "history.db")
    try:
        # The app stopped after recording the new run, before its worker could start.
        _dispatch(monkeypatch, _app(history=history, queue=[located]))
        app = _after_restart(monkeypatch, history)
        command = _dispatch(monkeypatch, app)
        install_model(monkeypatch, [Segment(0.0, 1.0, "new transcript", [])])
        events = _run_worker(monkeypatch, capsys, [command], effective=tr.get_effective_device)
        done, = [e for e in events if e["event"] == "done"]
        subtitle, = [Path(p) for p in done["outputs"] if p.endswith(".srt")]
        assert "new transcript" in subtitle.read_text(encoding="utf-8")
        copies = [path, *path.parent.glob(f"{path.name}.unverified-*")]
        assert any(p.is_file() and p.read_bytes() == before for p in copies)
    finally:
        history.close()


def test_declining_interrupted_locate_leaves_foreign_progress(endpoint_case, monkeypatch, tmp_path):
    earlier = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        earlier, [{"start": 0.0, "end": 1.0, "text": "earlier"}], 1.0, "en", 0.9, None,
    )
    located = relocate_task(TranscriptionTask("missing.wav"), earlier.file_path)
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[located]))
        history.mark_interrupted()
        monkeypatch.setattr(app_module.messagebox, "askyesno", lambda *a, **kw: False)
        app_module.App._maybe_offer_crash_resume(_app(history=history))
        assert not history.list_interrupted_transcriptions()
        assert cp.has_resume_checkpoint(earlier.file_path, earlier.resume_checkpoint_id)


def test_interrupted_retry_before_worker_preserves_previous_text(endpoint_case, monkeypatch, tmp_path, capsys):
    failed = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        failed, [{"start": 0.0, "end": 1.0, "text": "earlier"}], 1.0, "en", 0.9, None,
    )
    path = cp.checkpoint_path(failed.file_path)
    before = path.read_bytes()
    backend, model = tr._current_backend_and_model()
    plan = ts.SmallerModelRetryPlan(backend, "small", model)
    retry = ts.prepare_smaller_model_retry_task(failed, plan)
    retry.task_settings = {"vad_enabled": False}
    with HistoryDB(tmp_path / "history.db") as history:
        sent = _dispatch(monkeypatch, _app(history=history, queue=[retry]))
        command = _dispatch(monkeypatch, _after_restart(monkeypatch, history))
    assert not command["resume"]
    for key in ("retry_model", "retry_output_id", "retry_checkpoint_id", "retry_checkpoint_owner", "settings"):
        assert command[key] == sent[key]
    install_model(monkeypatch, [Segment(0.0, 1.0, "new transcript", [])])
    events = _run_worker(monkeypatch, capsys, [command], effective=tr.get_effective_device)
    done, = [e for e in events if e["event"] == "done"]
    assert any(retry.retry_output_id in p for p in done["outputs"])
    assert any(p.read_bytes() == before for p in path.parent.glob(f"{path.name}.unverified-*"))


def test_pending_retry_survives_another_exit_waiting_for_dispatch(endpoint_case, monkeypatch, tmp_path):
    failed = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        failed, [{"start": 0.0, "end": 1.0, "text": "earlier"}], 1.0, "en", 0.9, None,
    )
    backend, model = tr._current_backend_and_model()
    retry = ts.prepare_smaller_model_retry_task(failed, ts.SmallerModelRetryPlan(backend, "small", model))
    db_path = tmp_path / "history.db"
    with HistoryDB(db_path) as history:
        sent = _dispatch(monkeypatch, _app(history=history, queue=[retry]))
        pending, = _after_restart(monkeypatch, history).queue
        assert not pending.resume and pending.resume_interrupted_ids == (retry.history_id,)
    with HistoryDB(db_path) as history:
        app = _app(history=history, _when_worker_ready=lambda enqueue, **kw: enqueue())
        app_module.App._maybe_offer_crash_resume(app)
        command = _dispatch(monkeypatch, app)
        assert command["retry_checkpoint_id"] == sent["retry_checkpoint_id"]
        assert not history.list_interrupted_transcriptions()


@pytest.mark.parametrize("separate", [False, True])
def test_restart_keeps_dispatched_speakers_formats_and_selection(endpoint_case, monkeypatch, tmp_path, separate):
    task = TranscriptionTask(str(endpoint_case.audio))
    task.preserve_existing_run = separate
    task.output_formats = ["json", "docx"]
    task.task_settings = {"diarization_enabled": True, "diarization_num_speakers": 2}
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[task]))
        tr._write_periodic_checkpoint(
            task, [{"start": 0.0, "end": 1.0, "text": "interview"}], 1.0, "fr", 0.9, None,
        )
        for _ in range(2):
            command = _dispatch(monkeypatch, _after_restart(monkeypatch, history))
            assert command["resume_from_checkpoint"] == task.resume_checkpoint_id
            assert command["settings"] == task.task_settings
            assert command["output_formats"] == ["json", "docx"]


def test_an_ordinary_dispatch_does_not_claim_a_different_translation(endpoint_case, monkeypatch, tmp_path):
    source = str(endpoint_case.audio)
    first = TranscriptionTask(source)
    first.whisper_task = "translate"
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[first]))
        tr._write_periodic_checkpoint(
            first, [{"start": 0.0, "end": 1.0, "text": "translated"}], 1.0, "fr", 0.9, None,
            transcription_completed=True,
        )
        assert history.mark_interrupted() == 1
        second = TranscriptionTask(source)
        _dispatch(monkeypatch, _app(history=history, queue=[second]))
        restored, = _after_restart(monkeypatch, history).queue
        assert restored.whisper_task == "translate"
        assert restored.resume_from_checkpoint == first.resume_checkpoint_id
        assert restored.resume_interrupted_ids == (first.history_id,)


def test_later_finished_locate_must_match_speaker_options(endpoint_case, monkeypatch, tmp_path):
    first, second = (relocate_task(TranscriptionTask("missing.wav"), str(endpoint_case.audio)) for _ in range(2))
    first.task_settings = {"diarization_enabled": True}
    second.task_settings = {"diarization_enabled": False}
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[first]))
        history.mark_interrupted()
        _dispatch(monkeypatch, _app(history=history, queue=[second]))
        history.finish_transcription(second.history_id, "finished")
        row, = history.list_interrupted_transcriptions()
        assert not row["has_matching_finished_run"]


def test_later_finished_locate_matches_despite_a_new_owner(endpoint_case, monkeypatch, tmp_path):
    def locate():
        return relocate_task(TranscriptionTask("missing.wav"), str(endpoint_case.audio))

    with HistoryDB(tmp_path / "history.db") as history:
        first, second = locate(), locate()
        _dispatch(monkeypatch, _app(history=history, queue=[first]))
        history.mark_interrupted()
        _dispatch(monkeypatch, _app(history=history, queue=[second]))
        assert first.run_id != second.run_id
        history.finish_transcription(second.history_id, "finished")
        row, = history.list_interrupted_transcriptions()
        assert row["has_matching_finished_run"]


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("mode", ["locate", "retry"])
def test_restart_can_checkpoint_new_text_after_another_decoder_error(
    endpoint_case, monkeypatch, tmp_path, capsys, mode,
):
    source = str(endpoint_case.audio)
    if mode == "locate":
        first = relocate_task(TranscriptionTask("missing.wav"), source)
    else:
        failed = output_task(endpoint_case)
        failed.status = "error"
        failed.failed_model = "large-v3"
        failed.failed_backend = "faster_whisper"
        failed.failure_clue = {"exception_family": "MemoryError"}
        plan = ts.plan_smaller_model_retry(failed, {})
        assert plan is not None
        first = ts.prepare_smaller_model_retry_task(failed, plan)
        monkeypatch.setattr(tr, "_current_backend_and_model", lambda: (plan.backend, plan.model_name))

    history = HistoryDB(tmp_path / "history.db")
    try:
        _dispatch(monkeypatch, _app(history=history, queue=[first]))
        tr._write_periodic_checkpoint(
            first, [{"start": 0.0, "end": 1.0, "text": "before restart"}], 1.0, "en", 0.9, None,
        )
        assert cp.has_resume_checkpoint(source, first.resume_checkpoint_id)
        app = _after_restart(monkeypatch, history)
        command = _dispatch(monkeypatch, app)
        assert command["resume"]

        def tail():
            yield Segment(0.1, 0.6, "after restart", [])
            raise RuntimeError("decoder stopped")

        install_model(monkeypatch, tail(), duration=endpoint_case.duration - 1.0)
        events = _run_worker(monkeypatch, capsys, [command], effective=tr.get_effective_device)
        error, = [e for e in events if e["event"] == "error"]
        assert "decoder stopped" in error["message"]
        saved = cp.load_checkpoint(source)
        assert [s["text"] for s in saved["segments"]] == ["before restart", "after restart"]
        assert saved["resume_id"] != first.resume_checkpoint_id
        assert cp.has_resume_checkpoint(source, error["resume_checkpoint_id"])
    finally:
        history.close()


@pytest.mark.usefixtures("tail_only_decoder")
def test_restarted_locate_leaves_another_workers_new_checkpoint_intact(
    endpoint_case, monkeypatch, tmp_path, capsys,
):
    source = str(endpoint_case.audio)
    located = relocate_task(TranscriptionTask("missing.wav"), source)
    history = HistoryDB(tmp_path / "history.db")
    try:
        _dispatch(monkeypatch, _app(history=history, queue=[located]))
        tr._write_periodic_checkpoint(
            located, [{"start": 0.0, "end": 1.0, "text": "before restart"}], 1.0, "en", 0.9, None,
        )
        app = _after_restart(monkeypatch, history)
        command = _dispatch(monkeypatch, app)
        assert command["resume"]
        path = cp.checkpoint_path(source)
        replacement = []

        def tail():
            other = output_task(endpoint_case)
            tr._write_periodic_checkpoint(
                other, [{"start": 0.0, "end": 0.5, "text": "other worker"}], 0.5, "en", 0.9, None,
            )
            assert cp.has_resume_checkpoint(source, other.resume_checkpoint_id)
            replacement.append(path.read_bytes())
            yield Segment(0.1, 0.6, "after restart", [])

        install_model(monkeypatch, tail(), duration=endpoint_case.duration - 1.0)
        events = _run_worker(monkeypatch, capsys, [command], effective=tr.get_effective_device)
        done, = [e for e in events if e["event"] == "done" and not e.get("cancelled")]
        subtitle, = [Path(p) for p in done["outputs"] if p.endswith(".srt")]
        text = subtitle.read_text(encoding="utf-8")
        assert "before restart" in text and "after restart" in text
        assert len(replacement) == 1
        assert path.is_file() and path.read_bytes() == replacement[0]
    finally:
        history.close()


def test_repeated_restart_keeps_selected_progress_and_options(endpoint_case, monkeypatch, tmp_path):
    located = relocate_task(TranscriptionTask("missing.wav"), str(endpoint_case.audio))
    located.language = "fr"
    located.task_settings = {"vad_enabled": False, "word_timestamps": True}
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[located]))
        # The worker chose the default audio track after dispatch.
        located.audio_track = 2
        tr._write_periodic_checkpoint(
            located, [{"start": 0.0, "end": 1.0, "text": "earlier"}], 1.0, "fr", 0.9, None,
        )
        for _ in range(2):
            command = _dispatch(monkeypatch, _after_restart(monkeypatch, history))
            assert command["resume"] and command["resume_from_checkpoint"] == located.resume_checkpoint_id
            assert command["audio_track"] == 2
            assert command["language"] == "fr"
            assert command["settings"] == located.task_settings


def test_restart_does_not_resume_onto_replaced_media(endpoint_case, monkeypatch, tmp_path):
    located = relocate_task(TranscriptionTask("missing.wav"), str(endpoint_case.audio))
    with HistoryDB(tmp_path / "history.db") as history:
        _dispatch(monkeypatch, _app(history=history, queue=[located]))
        tr._write_periodic_checkpoint(
            located, [{"start": 0.0, "end": 1.0, "text": "earlier"}], 1.0, "fr", 0.9, None,
        )
        endpoint_case.audio.write_bytes(b"new media")
        app = _after_restart(monkeypatch, history)
        assert not any(task.resume or task.resume_from_checkpoint for task in app.queue)
        assert cp.has_resume_checkpoint(located.file_path, located.resume_checkpoint_id)
