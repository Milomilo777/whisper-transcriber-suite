"""The worker must receive the same recordings and resume choices that were accepted."""
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from app.dialogs import media_audio as dialog
from app.domain.log_line import to_person
from app.services.transcription_service import (
    SmallerModelRetryPlan, prepare_smaller_model_retry_task, transcribe_command,
)
from core import _checkpoint as cp, media_audio, transcriber as tr
from core.history import HistoryDB
from core.task import TranscriptionTask, apply_run_options, source_unchanged, task_run_options
from tests.app.test_added_file_with_saved_part import app, endpoint_case, stopped, track  # noqa: F401
from tests.core.test_transcription_endpoint_bounds import Segment, install_model
from tests.core.test_worker_correlation_id import _isolate_worker_state, _run_main, recorded  # noqa: F401


def _replace(path, *, change=True):
    other = path.with_name("other.wav")
    data = path.read_bytes()
    other.write_bytes(data[:-1] + bytes([data[-1] ^ int(change)]))
    other.replace(path)


@pytest.mark.parametrize("change", ["swap", "touch", "copy", "same"])
def test_batch_checks_survive_history(app, tmp_path, change):
    paths = [tmp_path / f"{name}.mp3" for name in ("first", "می‌شود", "讲座")]
    for path in paths:
        path.write_bytes(Path("assets/sample_clip.mp3").read_bytes())
    db = app.history = HistoryDB(tmp_path / "history.db")
    try:
        app._bulk_enqueue(list(map(str, paths)))
        assert len(app.queue) == 3
        db.mark_interrupted()
    finally:
        db.close()
    path = paths[-1]
    if change in ("swap", "copy"):
        _replace(path, change=change == "swap")
    elif change == "touch":
        os.utime(path, (1600000000, 1600000000))
    db = HistoryDB(tmp_path / "history.db")
    try:
        rows = db.list_interrupted_transcriptions()
        assert len(rows) == 3
        for row in rows:
            original = next(t for t in app.queue if t.file_path == row["file_path"])
            restored = TranscriptionTask(row["file_path"])
            apply_run_options(restored, row["run_options"])
            for task in (original, restored):
                assert source_unchanged(task) is (change != "swap" or task.file_path != str(path))
                assert transcribe_command(task).get("source_identity")
    finally:
        db.close()


def test_smaller_retry_preserves_selection(endpoint_case):
    task = TranscriptionTask(str(endpoint_case.audio))
    task.source_identity = media_audio.repair_identity(endpoint_case.audio)
    retry = prepare_smaller_model_retry_task(task, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    _replace(endpoint_case.audio)
    assert not source_unchanged(retry)
    assert transcribe_command(retry)["source_identity"] == list(task.source_identity)


@pytest.mark.parametrize("case", ["touch", "remount", "unknown", "changed-size"])
def test_legacy_stamp_needs_positive_evidence(endpoint_case, monkeypatch, case):
    source = endpoint_case.audio
    task = TranscriptionTask(str(source))
    task.source_identity = media_audio.repair_identity(source)
    if case == "touch":
        os.utime(source, (1600000000, 1600000000))
    elif case == "remount":
        monkeypatch.setattr("core.paths.keeps_file_identity", lambda _path: False)
        _replace(source, change=False)
    elif case == "unknown":
        def busy(path):
            raise PermissionError("share is busy")
        monkeypatch.setattr(media_audio, "repair_identity", busy)
    else:
        source.write_bytes(b"another recording")
    assert source_unchanged(task) is (case != "changed-size")


@pytest.mark.parametrize("change", ["original", "repair", "touch", "same", "late"])
def test_repair_worker_checks_both_inputs(endpoint_case, monkeypatch, recorded, change):
    source = endpoint_case.audio
    repair = cp.partials_dir() / "repaired-audio-123-abcd1234.wav"
    repair.write_bytes(source.read_bytes())
    copy = media_audio.RepairedAudio(repair, 1, 2)
    monkeypatch.setattr(dialog, "offer_repaired_audio", lambda *args: copy)
    failed = TranscriptionTask(str(source))
    failed.source_identity = media_audio.repair_identity(source)
    failed.status, failed.can_repair_audio = "error", True
    host = SimpleNamespace(queue=[failed], workers=[], refresh=Mock(), _closing=False,
                           _selected_tasks=lambda: [failed], _active_dup_in_queue=lambda path: False)
    ui.App._repair_selected_task(host)
    restored = TranscriptionTask(str(source))
    apply_run_options(restored, task_run_options(host.queue[-1], dispatched=True))
    command = transcribe_command(restored)
    if change in ("original", "repair"):
        _replace(source if change == "original" else repair)
    elif change == "touch":
        os.utime(repair, (1600000000, 1600000000))
    elif change == "late":
        def replace_during_preparation(path, **kwargs):
            _replace(repair)
            return path, ""
        monkeypatch.setattr(tr, "_maybe_denoise", replace_during_preparation)
    install_model(monkeypatch, [Segment(0, 1)])
    _run_main(monkeypatch, [command, {"action": "shutdown"}], tr.transcribe)
    if change in ("original", "repair", "late"):
        assert not endpoint_case.writes
        assert any(e["event"] == "error" and "changed" in str(e) for e in recorded)
    else:
        assert endpoint_case.writes, recorded
    assert restored.source_identity == failed.source_identity
    assert restored.repair_identity == copy.identity
    retry = prepare_smaller_model_retry_task(restored, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    assert transcribe_command(retry)["repair_digest"] == copy.digest
    assert transcribe_command(retry)["repair_identity"] == list(copy.identity)


@pytest.mark.parametrize("change", ["same-stat", "touch", "no-identity", "share"])
def test_smaller_retry_worker_stops_only_known_differences(app, endpoint_case, monkeypatch, recorded, change):
    from core import worker

    source = endpoint_case.audio
    app._bulk_enqueue([str(source)])
    failed, = app.queue
    if change == "no-identity":
        failed = TranscriptionTask(str(source))
    retry = prepare_smaller_model_retry_task(failed, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    command = transcribe_command(retry)
    if change == "same-stat":
        before = source.stat()
        source.write_bytes(source.read_bytes()[:-1] + b"x")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif change == "touch":
        os.utime(source, (1600000000, 1600000000))
    elif change == "share":
        original = media_audio.repair_identity
        monkeypatch.setattr(media_audio, "repair_identity", lambda path: (*original(path)[:2], 0))
    monkeypatch.setattr(worker, "_guard_smaller_model_retry", lambda *args: None)
    calls = []
    _run_main(monkeypatch, [command, {"action": "shutdown"}], lambda task, *a, **kw: calls.append(task))
    assert bool(calls) is (change != "same-stat"), recorded


@pytest.mark.parametrize("choice", ["selected", "declined", "replaced", "while-loading"])
def test_waiting_resume_survives_restart(stopped, tmp_path, monkeypatch, choice):
    db = stopped.app.history = HistoryDB(tmp_path / "history.db")
    stopped.answer.value = choice != "declined"
    try:
        stopped.app._bulk_enqueue([str(stopped.audio)])
        db.mark_interrupted()
    finally:
        db.close()
    db = HistoryDB(tmp_path / "history.db")
    try:
        if choice == "replaced":
            cp.checkpoint_path(str(stopped.audio)).unlink()
            tr._write_periodic_checkpoint(TranscriptionTask(str(stopped.audio)),
                                          [{"start": 0., "end": 1., "text": "another run"}], 1., "en", .9, None)

        def load(ready, **kw):
            if choice == "while-loading":
                cp.checkpoint_path(str(stopped.audio)).unlink()
            ready()

        host = SimpleNamespace(history=db, queue=[], log=Mock(), refresh=Mock(), _when_worker_ready=load)
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
        ui.App._maybe_offer_crash_resume(host)
        if choice in ("replaced", "while-loading"):
            assert not host.queue
            assert any("add the file again" in str(to_person(call.args[0])).lower() for call in host.log.call_args_list)
        else:
            task, = host.queue
            command = transcribe_command(task)
            assert command["resume"] is (choice == "selected")
            assert command.get("resume_from_checkpoint") == (stopped.saved["resume_id"] if choice == "selected" else None)
    finally:
        db.close()
