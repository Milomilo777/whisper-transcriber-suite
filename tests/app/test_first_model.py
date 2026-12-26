"""A sample download must never switch the model for real files."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.app import App
from app.dialogs.model_download import ModelDownloadDialog
from app.services.transcription_service import TranscriptionService
from app.widgets.tabs import task_status_label
from core import live_model, sample_clip, task_settings
from core.history import HistoryDB
from core.media_audio import repair_identity
from core.task import TranscriptionTask


def window(tmp_path):
    cfg = live_model.live_model_config({"hub_folder": str(tmp_path)}, "small")
    app = SimpleNamespace(app_config=cfg, queue=[], log=MagicMock(), refresh=MagicMock(),
                          history=HistoryDB(tmp_path / "history.db"), model_setup_running=False,
                          _closing=False, _model_bytes_present=lambda: False, model_ready=False,
                          _same_job_active=lambda t: False, _ask_model_download=MagicMock(return_value=True),
                          _open_model_download_modal=MagicMock(return_value=False),
                          status_var=MagicMock(), pb={}, nb=MagicMock(), t2=object(),
                          _ensure_transcribe_ready=MagicMock(return_value=True),
                          _run_input_check=lambda work, done: done(work()))
    return app


@pytest.mark.parametrize("sample", [True, False])
def test_cancel_reopen_and_continue_once(tmp_path, sample):
    a = window(tmp_path)
    path = tmp_path / "می‌روم 录音.mp3"
    path.write_bytes(b"a")
    task = TranscriptionTask(str(path))
    task.source_identity = repair_identity(path)
    task.open_when_done = sample
    task.language = "en" if sample else "fa"
    task.clip_start = 1.5
    original = dict(a.app_config)
    App._wait_for_model(a, [task], sample=sample)
    assert a.queue == [task] and task.status == "paused"
    assert "model" in task_status_label(task).lower()
    assert a.app_config == original
    assert a._open_model_download_modal.call_args.kwargs["sample"] is sample
    a.history.close()
    b = window(tmp_path)
    b.history.mark_interrupted()
    App._restore_model_waits(b)
    App._restore_model_waits(b)
    t, = b.queue
    assert (t.file_path, t.language, t.clip_start) == (str(path), task.language, 1.5)
    assert t.status == "paused" and t.open_when_done == sample
    b._open_model_download_modal.assert_not_called()
    b._open_model_download_modal.return_value = True
    App.resume(b, t)
    assert t.status == "waiting" and t.sample_model == ("tiny.en" if sample else "")
    assert b.app_config == original
    assert t.queue_selection == task_settings.model_selection(original)
    row = b.history.insert_transcription(t.file_path, waiting_id=t.waiting_history_id)
    assert row == task.history_id and not b.history.model_waits()
    b.history.close()


def test_file_change_and_cloud_switch_do_not_resume(tmp_path):
    a = window(tmp_path)
    path = tmp_path / "sound.mp3"
    path.write_bytes(b"a")
    t = TranscriptionTask(str(path))
    t.source_identity = repair_identity(path)
    App._wait_for_model(a, [t])
    a._open_model_download_modal.reset_mock()
    a.app_config["transcribe_backend"] = "cloud_stt"
    App.resume(a, t)
    a.app_config["transcribe_backend"] = "faster_whisper"
    path.write_bytes(b"another file")
    App.resume(a, t)
    assert t.status == "paused"
    a._open_model_download_modal.assert_not_called()
    App._dismiss_waiting_resume(a, t)
    assert not a.history.model_waits()
    a.history.close()


def test_sample_only_uses_tiny_when_configured_model_missing(monkeypatch, tmp_path):
    app = window(tmp_path)
    clip = tmp_path / "sample.mp3"
    clip.write_bytes(b"clip")
    monkeypatch.setattr(sample_clip, "prepare_working_copy", lambda: str(clip))
    App.try_sample_clip(app)
    assert app.queue[0].sample_model == "tiny.en"
    assert app.app_config["whisper_model"] == "small"
    app.queue.clear()
    app._model_bytes_present = lambda: True
    App.try_sample_clip(app)
    assert not app.queue[0].sample_model
    app.history.close()


def test_transfer_phases_and_stable_estimate(monkeypatch):
    dialog = MagicMock()
    dialog.pb = {}
    dialog._rates = []
    for sec, done, label in [(0, 0, "Connecting"), (1, 80, "Continuing"), (2, 81, "Continuing"),
                             (3, 128, "Continuing"), (4, 130, "Continuing")]:
        monkeypatch.setattr("time.monotonic", lambda: sec)
        ModelDownloadDialog._apply_progress(dialog, dict(downloaded=done, retained=80 if done else 0, total=200, speed=9,
                                                         remaining=27, status="Downloading model..."))
        assert label in dialog.status_var.set.call_args.args[0]
        assert "00:27" not in dialog.remaining_var.set.call_args.args[0]
    for sec in range(5, 13):
        monkeypatch.setattr("time.monotonic", lambda: sec)
        ModelDownloadDialog._apply_progress(dialog, dict(downloaded=130+(sec-4)*2, total=200,
                                                         speed=2, remaining=27))
    assert "00:27" in dialog.remaining_var.set.call_args.args[0]
    ModelDownloadDialog._apply_progress(dialog, dict(downloaded=200, total=200, remaining=None))
    assert "Checking" in dialog.status_var.set.call_args.args[0]


def test_selected_checkpoint_survives_model_wait(tmp_path):
    a = window(tmp_path)
    path = tmp_path / "صدا.wav"
    path.write_bytes(b"a")
    t = TranscriptionTask(str(path))
    t.source_identity = repair_identity(path)
    t.resume = True
    t.resume_from_checkpoint = "a" * 32
    App._wait_for_model(a, [t])
    a.queue.clear()
    App._restore_model_waits(a)
    restored, = a.queue
    assert restored.resume and restored.resume_from_checkpoint == t.resume_from_checkpoint
    a.history.close()


def test_sample_worker_not_ready_for_real_file(tmp_path):
    a = window(tmp_path)
    w = dict(process=SimpleNamespace(poll=lambda: None), ready=True,
             sample_model="tiny.en", task=None)
    a.workers = [w]
    a.parallel_workers = 1
    a.queue = [TranscriptionTask(str(tmp_path / "real.mp3"))]
    svc = TranscriptionService(a)
    svc.start_worker = MagicMock()
    svc.retire_worker = MagicMock(side_effect=a.workers.remove)
    svc._refresh_device_badge = MagicMock()
    svc.update_model_state()
    assert not a.worker_ready and not a.model_ready
    svc.dispatch_waiting()
    svc.retire_worker.assert_called_once_with(w)
    svc.start_worker.assert_called_once_with(temporary=True)
    a.history.close()


def test_repeat_continue_does_not_download_twice(tmp_path):
    a = window(tmp_path)
    p = tmp_path / "sample.wav"
    p.write_bytes(b"speech")
    task = TranscriptionTask(str(p))
    task.source_identity = repair_identity(p)
    App._wait_for_model(a, [task])
    callbacks = []
    a._run_input_check = lambda work, done: callbacks.append(lambda: done(work()))
    App.resume(a, task)
    App.resume(a, task)
    assert len(callbacks) == 1
    callbacks[0]()
    App.resume(a, task)
    assert len(callbacks) == 2
    a.history.close()


def test_sample_space_does_not_require_space_for_large_model(tmp_path):
    from app.dialogs import quick_start as qs
    choice = SimpleNamespace(model_slug="large-v3", language_model=None)
    assert qs._space_problem({}, choice, tmp_path, 1024**3)
    assert not qs._space_problem({}, choice, tmp_path, 1024**3, sample=True)


@pytest.mark.parametrize("detail", [{}, {"observed_code": "ct2_bad_alloc", "message": "bad allocation"}])
def test_sample_loader_failure_never_prompts_for_the_main_model(monkeypatch, detail):
    from core._errors import OUT_OF_MEMORY_NOTE
    from tests.app.test_transcription_dispatch_and_startup_errors import _app, _idle_worker

    worker = dict(_idle_worker(), ready=False, token="clip", sample_model="tiny.en")
    task = TranscriptionTask("sample_clip.mp3")
    task.sample_model = "tiny.en"
    app = _app(queue=[task], workers=[worker], model_setup_running=False, refresh=MagicMock())
    svc = TranscriptionService(app)
    monkeypatch.setattr(svc, "_stop_in_background", MagicMock())
    monkeypatch.setattr(svc, "start_worker", MagicMock())
    app.worker_events.put({"event": "startup_error", "_token": "clip", **detail})
    svc._poll_once()
    assert not getattr(app, "_model_setup_scheduled", False)
    assert task.status == "error" and task.error_reason
    assert (task.error_reason == OUT_OF_MEMORY_NOTE) == bool(detail)
    assert worker not in app.workers


def test_cancel_during_sample_load_retires_idle_worker(monkeypatch):
    from tests.app.test_transcription_dispatch_and_startup_errors import _app, _idle_worker

    worker = dict(_idle_worker(), sample_model="tiny.en")
    app = _app(workers=[worker])
    svc = TranscriptionService(app)
    monkeypatch.setattr(svc, "_stop_in_background", MagicMock())
    svc.dispatch_waiting()
    assert worker not in app.workers


def test_files_keep_the_normal_load_gate(tmp_path):
    a = window(tmp_path)
    path = tmp_path / "voice.wav"
    path.write_bytes(b"a")
    t = TranscriptionTask(str(path))
    t.source_identity = repair_identity(path)
    a._open_model_download_modal.return_value = True
    a._ensure_transcribe_ready.return_value = False
    App._wait_for_model(a, [t])
    assert t.status == "paused"
    a._ensure_transcribe_ready.assert_called_once()
    a.history.close()


def test_new_quick_start_has_a_slug_before_path_resolution(tmp_path):
    app = window(tmp_path)
    app.app_config.pop("model_path")
    assert App._needs_model_download(app)
    app._model_bytes_present = lambda: True
    assert not App._needs_model_download(app)
    app.history.close()
