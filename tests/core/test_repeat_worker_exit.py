"""Resume can itself lose its worker before it gets to save another segment."""
import time
from contextlib import closing

import pytest

from app.app import App
from app.services.transcription_service import TranscriptionService, task_correlation_id
from core import _checkpoint as cp, transcriber
from core.history import HistoryDB
from core.task import task_run_options
from tests.core.test_hard_worker_death_resume import _app_task, _kill, _resume_enabled, _save
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def _accept_offer(history):
    app = _app(history=history, _when_worker_ready=lambda ready, **kw: ready())
    App._maybe_offer_crash_resume(app)
    return app.queue


def _save_legacy(source, text):
    return cp.write_checkpoint(
        source, backend="faster_whisper", model_name="small", language="en",
        language_probability=0.9, cfg_fingerprint="test", last_end_time=1.0,
        segments=[{"start": 0.0, "end": 1.0, "text": text}],
        checkpoint_time=1, transcription_completed=True,
    )


@pytest.mark.parametrize("change", ["none", "replaced", "media", "after-error"])
def test_legacy_offer_after_repeat_worker_exit(endpoint_case, monkeypatch, tmp_path, change):
    from tests.core.test_task_settings import _service_with

    source = str(endpoint_case.audio)
    _save_legacy(source, "original text")
    token = cp.checkpoint_offer_token(source)
    assert token and len(token) == 64
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    path = tmp_path / "history.db"
    with HistoryDB(path) as history:
        history.insert_transcription(source)
        history.mark_interrupted()
        task, = _accept_offer(history)
        service, worker, sent = _service_with({}, [task], monkeypatch)
        service.app.history = history
        service.dispatch_waiting()
        assert worker["task"] is task and sent[0]["resume_offer_token"] == token
        assert not history.list_interrupted_transcriptions()
        if change == "replaced":
            _save_legacy(source, "different text")
        elif change == "media":
            endpoint_case.audio.write_bytes(b"replacement media with different size")
        app = _kill(monkeypatch, task, history=history)
        assert not task.resume_checkpoint_id
        assert _resume_enabled(app, task) == (change in ("none", "after-error"))
        if change == "after-error":
            _save_legacy(source, "different text")

    with HistoryDB(path) as history:
        queue = _accept_offer(history)
        if change != "none":
            assert not queue
            return
        again, = queue
        assert again.resume and not again.resume_from_checkpoint
        assert again.resume_offer_token == token
        App._dismiss_waiting_resume(_app(history=history), again)
        assert not history.list_resumable_transcription_failures()
        assert cp.checkpoint_offer_token(source) == token


@pytest.mark.parametrize("previous", [False, True])
def test_decline_protects_a_new_unreceipted_save(endpoint_case, monkeypatch, tmp_path, previous):
    source = str(endpoint_case.audio)
    if previous:
        _save_legacy(source, "old")

    def replace(*args, **kwargs):
        _save_legacy(source, "new")
        return False

    monkeypatch.setattr("app.app.messagebox.askyesno", replace)
    with HistoryDB(tmp_path / "history.db") as history:
        history.insert_transcription(source)
        history.mark_interrupted()
        assert not _accept_offer(history)
        assert cp.load_checkpoint(source)["segments"][0]["text"] == "new"


@pytest.mark.parametrize("legacy", [False, True])
def test_worker_refuses_a_replacement_after_enqueue(endpoint_case, monkeypatch, tmp_path, capsys, legacy):
    from app.services.transcription_service import transcribe_command
    from tests.core.test_gpu_fallback_warning import _run_worker

    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    original = output_task(endpoint_case)
    if legacy:
        _save_legacy(original.file_path, "old")
    else:
        assert _save(original, completed=True)
    with HistoryDB(tmp_path / "history.db") as history:
        history.insert_transcription(original.file_path)
        history.mark_interrupted()
        pending, = _accept_offer(history)
    command = transcribe_command(pending)
    if legacy:
        _save_legacy(original.file_path, "new")
    else:
        assert _save(output_task(endpoint_case), completed=True) != original.resume_checkpoint_id
    saved = cp.checkpoint_path(original.file_path)
    before = saved.read_bytes()
    events = _run_worker(monkeypatch, capsys, [command], effective=transcriber.get_effective_device)
    assert any(e["event"] == "error" and "checkpoint changed" in e["message"] for e in events)
    assert not endpoint_case.writes
    assert saved.read_bytes() == before


def test_legacy_offer_cannot_fall_through_to_a_cloud_decoder(endpoint_case, monkeypatch, tmp_path, capsys):
    from app.services.transcription_service import transcribe_command
    from tests.core.test_gpu_fallback_warning import _run_worker
    from core import worker

    original = output_task(endpoint_case)
    receipt = _save(original)
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "history.db") as history:
        history.insert_transcription(original.file_path)
        history.mark_interrupted()
        pending, = _accept_offer(history)
    command = transcribe_command(pending)
    monkeypatch.setattr(transcriber, "_current_backend_and_model", lambda: ("google_cloud_stt", "other"))
    monkeypatch.setattr(worker, "transcribe", lambda *a, **k: pytest.fail("unexpected full decode"))
    events = _run_worker(monkeypatch, capsys, [command], effective=transcriber.get_effective_device)
    assert any(e["event"] == "error" for e in events)
    assert cp.has_resume_checkpoint(original.file_path, receipt)


@pytest.mark.parametrize("accept", [True, False])
def test_prompt_never_consumes_a_later_receipt(endpoint_case, monkeypatch, tmp_path, accept):
    original = output_task(endpoint_case)
    before = _save(original)
    other = output_task(endpoint_case)

    def replace_during_prompt(*args, **kwargs):
        assert _save(other) != before
        return accept

    monkeypatch.setattr("app.app.messagebox.askyesno", replace_during_prompt)
    with HistoryDB(tmp_path / "history.db") as history:
        history.insert_transcription(original.file_path)
        history.mark_interrupted()
        assert not _accept_offer(history)
        assert cp.has_resume_checkpoint(other.file_path, other.resume_checkpoint_id)
        if accept:
            assert len(history.list_interrupted_transcriptions()) == 1


@pytest.mark.parametrize("change", ["none", "replaced", "new-write", "media"])
def test_interrupted_resume_survives_an_early_worker_exit(endpoint_case, monkeypatch, tmp_path, change):
    from tests.core.test_task_settings import _service_with

    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    original = output_task(endpoint_case)
    receipt = _save(original)
    assert receipt
    path = tmp_path / "history.db"
    with HistoryDB(path) as history:
        history.insert_transcription(original.file_path)
        history.mark_interrupted()
        resumed, = _accept_offer(history)
        service, worker, sent = _service_with({}, [resumed], monkeypatch)
        service.app.history = history
        service.dispatch_waiting()
        assert worker["task"] is resumed and sent[0]["resume"]
        assert not sent[0].get("resume_from_checkpoint")  # Ordinary restart rules still apply.
        assert not history.list_interrupted_transcriptions()
        expected = receipt
        if change in ("replaced", "new-write"):
            replacement = output_task(endpoint_case)
            if change == "new-write":
                replacement.run_id = resumed.run_id
            latest = _save(replacement)
            assert latest and latest != receipt
            expected = latest if change == "new-write" else ""
        elif change == "media":
            endpoint_case.audio.write_bytes(b"changed")
            expected = ""
        app = _kill(monkeypatch, resumed, history=history)
        assert resumed.status == "error"
        assert resumed.resume_checkpoint_id == expected
        assert _resume_enabled(app, resumed) == bool(expected)

    with HistoryDB(path) as history:
        assert [t.resume_from_checkpoint for t in _accept_offer(history)] == ([expected] if expected else [])


@pytest.mark.usefixtures("tail_only_decoder")
def test_kill_before_next_checkpoint_keeps_selected_progress(endpoint_case, monkeypatch, tmp_path):
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: True)
    original = output_task(endpoint_case)
    receipt = _save(original)
    assert receipt
    db = tmp_path / "history.db"
    first = _app_task(endpoint_case, original.run_id)
    with closing(HistoryDB(db)) as history:
        first.history_id = history.insert_transcription(first.file_path)
        _kill(monkeypatch, first, history=history)
        assert first.resume_checkpoint_id == receipt

    with closing(HistoryDB(db)) as history:
        resumed, = _accept_offer(history)
        assert resumed.resume and resumed.resume_from_checkpoint == receipt
        assert resumed.run_id and resumed.run_id != first.run_id
        resumed.history_id = history.insert_transcription(
            resumed.file_path, run_options=task_run_options(resumed),
        )
        resumed.status = "running"
        resumed.start_time = time.time() - 5
        app = _kill(monkeypatch, resumed, history=history)
        assert resumed.status == "error"
        enabled = _resume_enabled(app, resumed)

    with closing(HistoryDB(db)) as history:
        offered = [t.resume_from_checkpoint for t in _accept_offer(history)]

    # Prove the exact selected checkpoint still works, beyond just checking its header.
    assert cp.has_resume_checkpoint(first.file_path, receipt)
    control = output_task(endpoint_case)
    control.resume = True
    control.resume_from_checkpoint = receipt
    install_model(monkeypatch, [Segment(0.1, 0.6, "tail", [])], duration=endpoint_case.duration - 1.0)
    assert transcriber.resume_transcription(control)
    assert [s["text"] for s in endpoint_case.writes[-1]] == ["prior", "tail"]
    assert (enabled, offered) == (True, [receipt])


@pytest.mark.parametrize("scenario", ["owned", "other", "unsent"])
def test_fresh_decode_error_rechecks_unreported_progress(endpoint_case, monkeypatch, tmp_path, scenario):
    writer = output_task(endpoint_case)
    writer.audio_track = 1
    with monkeypatch.context() as patch:
        patch.setattr(cp, "has_resume_checkpoint", lambda *a: False)
        assert not _save(writer)
    receipt = writer.published_checkpoint_id
    assert receipt and cp.has_resume_checkpoint(writer.file_path, receipt)
    task = _app_task(endpoint_case, writer.run_id if scenario != "other" else "0123456789abcdef")
    with HistoryDB(tmp_path / "history.db") as db:
        task.history_id = db.insert_transcription(task.file_path)
        slot = {"id": 1, "task": task, "process": _Alive(), "ready": True,
                "token": "decode", "last_event_at": time.monotonic()}
        app = _app(history=db, workers=[slot])
        service = TranscriptionService(app)
        monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **kw: None)
        monkeypatch.setattr(service, "_run_finish_hooks", lambda *a, **kw: None)
        monkeypatch.setattr(service, "retire_worker", lambda worker: None)
        app.worker_events.put({"event": "error", "_worker_id": 1, "_token": "decode", "_pid": _Alive.pid,
                               "task_id": task_correlation_id(task), "message": "decode stopped",
                               "dispatch_failed": scenario == "unsent"})
        service.poll()
        assert task.status == "error"
        assert task.resume_checkpoint_id == (receipt if scenario == "owned" else "")
        assert bool(db.list_resumable_transcription_failures()) == (scenario == "owned")
        if scenario == "owned":
            assert task.audio_track == 1


@pytest.mark.parametrize("change", ["none", "media", "replaced", "new-write"])
def test_resume_error_keeps_only_verified_progress(endpoint_case, monkeypatch, tmp_path, change):
    original = output_task(endpoint_case)
    receipt = _save(original)
    resumed = _app_task(endpoint_case, "0123456789abcdef", resume=True, resume_from_checkpoint=receipt)
    expected = receipt
    if change == "media":
        endpoint_case.audio.write_bytes(b"changed")
        expected = ""
    elif change in ("replaced", "new-write"):
        writer = output_task(endpoint_case)
        if change == "new-write":
            writer.run_id = resumed.run_id
        latest = _save(writer)
        assert latest and latest != receipt
        expected = latest if change == "new-write" else ""

    with HistoryDB(tmp_path / "history.db") as db:
        resumed.history_id = db.insert_transcription(resumed.file_path)
        app = _app(history=db, workers=[{"id": 1, "task": resumed, "process": _Alive(), "ready": True,
                                        "token": "retry", "last_event_at": time.monotonic()}])
        service = TranscriptionService(app)
        monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **kw: None)
        monkeypatch.setattr(service, "_run_finish_hooks", lambda *a, **kw: None)
        app.worker_events.put({"event": "error", "_worker_id": 1, "_token": "retry",
                               "_pid": _Alive.pid, "task_id": task_correlation_id(resumed),
                               "message": "decode failed"})
        service.poll()
        assert resumed.status == "error"
        assert resumed.resume_checkpoint_id == expected
        assert bool(db.list_resumable_transcription_failures()) == bool(expected)
