"""Model-dependent guidance must match the job the queue will actually run."""
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

from app import app as ui
from app.dialogs import english_only_model, presets
from app.services.transcription_service import TranscriptionService
from core import media_audio, model_manager
from core.task import TranscriptionTask
from tests.core.test_presets_accuracy import _Var, host


def test_locate_checks_the_original_language_against_the_current_model(
    tmp_path, monkeypatch, run_batch_checks_inline,
):
    failed = TranscriptionTask(str(tmp_path / "absent.wav"))
    failed.language, failed.status = "fr", "error"
    replacement = tmp_path / "restored.wav"
    replacement.touch()
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    app.queue = [failed]
    app.app_config = {"whisper_model": "tiny.en", "model": model_manager.catalog_resolve_entry({}, "tiny.en"),
                      "transcribe_backend": "faster_whisper", "output_formats": ["srt"]}
    app._selected_transcribe_language = lambda: "en"
    app.transcribe_lang_var = _Var("English")
    app._ensure_transcribe_ready = Mock(return_value=True)
    app.refresh = Mock()
    app.log = Mock()
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}], "format": {"duration": "60"}})
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(replacement))
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    ask = Mock(return_value=english_only_model.CHOICE_CANCEL)
    monkeypatch.setattr(english_only_model, "ask_english_only", ask)
    # The normal interactive model check rejects this combination on Cancel.
    assert not app._confirm_english_only_model(language_override=failed.language)
    ask.reset_mock()
    app._locate_task_file(failed)
    assert app.queue == [failed], [(t.status, t.language, app.app_config["whisper_model"]) for t in app.queue]
    ask.assert_called_once()
    app._ensure_transcribe_ready.assert_not_called()


def test_reruns_check_saved_languages_before_loading(monkeypatch, tmp_path, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    app.app_config = {"whisper_model": "tiny.en"}
    app.log = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    (tmp_path / "talk.wav").touch()
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.status = "finished"
    task.languages = ("en", "fr")
    app.queue = [task]
    ask = Mock(return_value=english_only_model.CHOICE_CANCEL)
    monkeypatch.setattr(english_only_model, "ask_english_only", ask)
    monkeypatch.setattr(model_manager, "model_downloaded", lambda *a: True)
    app._rerun_task(task)
    app._bulk_rerun([task])
    assert ask.call_count == 2
    app.transcription_service.ensure_worker_ready.assert_not_called()
    assert app.queue == [task]


def test_missing_rerun_locates_before_loading_and_accepts_a_restored_file(tmp_path, run_batch_checks_inline):
    path = tmp_path / "گفتگو.mp3"
    failed = TranscriptionTask(str(path))
    failed.status = "error"
    failed.failure_clue = {"observed_code": "file_not_found", "failure_site": "worker.prepare"}
    failed.clip_start = 60
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    app.queue = [failed]
    app.log = Mock()
    app.refresh = Mock()
    app._locate_task_file = Mock()
    load = Mock(return_value=True)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=load)

    app._rerun_task(failed)
    app._locate_task_file.assert_called_once_with(failed)
    load.assert_not_called()
    assert app.queue == [failed]

    path.touch()
    app._rerun_task(failed)
    load.assert_called_once()
    (retry,) = app.queue  # in place of the failed row
    assert retry is not failed and retry.clip_start == 60 and retry.file_path == str(path)


def test_rerun_rechecks_queued_source_without_worker_clue(tmp_path, run_batch_checks_inline):
    from core.task import source_unchanged

    path = tmp_path / "گفتگو.wav"
    path.write_bytes(b"queued")
    failed = TranscriptionTask(str(path))
    failed.source_identity = media_audio.repair_identity(path)
    path.unlink()
    assert not source_unchanged(failed)
    failed.status = "error"
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    app.queue = [failed]
    app.log = app.refresh = Mock()
    app._locate_task_file = Mock()
    load = Mock(side_effect=lambda app: path.write_bytes(b"unrelated"))
    app.transcription_service = SimpleNamespace(ensure_worker_ready=load)
    app._rerun_task(failed)
    load.assert_not_called()
    app._locate_task_file.assert_called_once_with(failed)

    path.write_bytes(b"restored")
    app._rerun_task(failed)
    load.assert_called_once()
    (retry,) = app.queue  # in place of the failed row
    assert retry is not failed and not source_unchanged(retry)


def test_bulk_rerun_isolates_unreadable_paths(tmp_path, monkeypatch, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    paths = [tmp_path / name for name in ("denied.wav", "ready.wav")]
    for path in paths:
        path.touch()
    failed, ready = [TranscriptionTask(str(path)) for path in paths]
    failed.status = ready.status = "error"
    app.queue = [failed, ready]
    app.log = Mock()
    app.refresh = Mock()
    app._locate_task_file = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    identity = media_audio.repair_identity

    def inaccessible(path):
        if path == paths[0]:
            raise PermissionError("busy")
        return identity(path)

    monkeypatch.setattr(media_audio, "repair_identity", inaccessible)
    app._bulk_rerun(list(app.queue))
    assert app.queue[0] is failed and ready not in app.queue  # only the row that got a new run goes
    assert len(app.queue) == 2 and app.queue[-1].file_path == ready.file_path
    app._locate_task_file.assert_not_called()
    assert "denied.wav" in str(app.log.call_args_list)


def test_missing_bulk_rerun_skips_missing_and_removed_tasks(tmp_path, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    failed, removed, ready = [TranscriptionTask(str(tmp_path / name))
                              for name in ("gone.wav", "removed.wav", "ready.wav")]
    failed.status = "error"
    failed.failure_clue = {"observed_code": "file_not_found", "failure_site": "worker.decode"}
    (tmp_path / "ready.wav").touch()
    (tmp_path / "removed.wav").touch()
    removed.status = ready.status = "finished"
    app.queue = [failed, removed, ready]
    app.log = Mock()
    app.refresh = Mock()
    app._locate_task_file = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    pending = []
    app._run_input_check = lambda work, done: pending.append(lambda: done(work()))
    app._bulk_rerun(list(app.queue))
    assert len(pending) == 1
    app.queue.remove(removed)
    pending[0]()
    assert len(app.queue) == 3 and app.queue[-1].file_path == ready.file_path
    app._locate_task_file.assert_not_called()
    assert "gone.wav" in str(app.log.call_args_list)


def test_missing_rerun_rejects_stale_checks_and_engine_switches(tmp_path, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    path = tmp_path / "missing.wav"
    task = TranscriptionTask(str(path))
    task.status = "error"
    task.failure_clue = {"observed_code": "file_not_found"}
    app.queue = [task]
    app.log = Mock()
    app.refresh = Mock()
    app._locate_task_file = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    pending = []
    app._run_input_check = lambda work, done: pending.append(lambda: done(work()))
    app._rerun_task(task)
    app._rerun_task(task)
    pending[1]()
    pending[0]()
    app._locate_task_file.assert_called_once_with(task)

    path.touch()
    app._rerun_task(task)
    app.app_config["transcribe_backend"] = "cloud_stt"
    pending[2]()
    app.transcription_service.ensure_worker_ready.assert_not_called()
    assert app.queue == [task]


def test_direct_rerun_supersedes_pending_bulk_check(tmp_path, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    missing, ready = [TranscriptionTask(str(tmp_path / name)) for name in ("gone.wav", "ready.wav")]
    missing.status, ready.status = "error", "finished"
    missing.failure_clue = {"observed_code": "file_not_found"}
    app.queue = [missing, ready]
    app.log = Mock()
    app.refresh = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    pending = []
    app._run_input_check = lambda work, done: pending.append(lambda: done(work()))
    app._bulk_rerun(list(app.queue))
    (tmp_path / "ready.wav").touch()
    app._rerun_task(ready)
    pending[1]()
    assert len(app.queue) == 3 and app.queue[-1].source_identity
    app.queue[-1].status = "finished"
    pending[0]()
    assert len(app.queue) == 3


def _show_memory_advice(host):
    app = host
    app.log = Mock()
    app.workers = []
    app.transcription_service = TranscriptionService(app)
    app.transcribe_model_var = _Var("")
    app.transcribe_model_combo = Mock()
    app._refresh_model_status = Mock()
    app.low_memory_banner = Mock()
    app.low_memory_banner.winfo_manager.return_value = ""
    app.low_memory_banner_var = _Var("")
    for method in (ui.App.show_low_memory_warning, ui.App._dismiss_low_memory_warning,
                   ui.App._refresh_model_selector, ui.App._sync_model_picker_for_engine):
        setattr(app, method.__name__, MethodType(method, app))
    event = {"model": app.app_config["model"]["name"], "smaller": "base"}
    assert event["model"] != app.app_config["whisper_model"]
    app.transcription_service._show_low_memory_warning({}, event)
    app.low_memory_banner.pack.assert_called_once()
    app.low_memory_banner.winfo_manager.return_value = "pack"
    return app


def test_preset_clears_the_previous_models_low_memory_advice(host):
    app = _show_memory_advice(host)
    presets.apply_settings(app, {"whisper_model": "tiny"})
    assert app.app_config["whisper_model"] == "tiny"
    assert app.low_memory_banner.pack_forget.called, app.low_memory_banner_var.get()


def test_model_refresh_keeps_current_advice_until_the_engine_changes(host):
    app = _show_memory_advice(host)
    app._refresh_model_selector()
    app.low_memory_banner.pack_forget.assert_not_called()
    app.app_config["transcribe_backend"] = "mlx_whisper"
    app._sync_model_picker_for_engine()
    app.low_memory_banner.pack_forget.assert_called_once()
    app._sync_model_picker_for_engine()
    app.low_memory_banner.pack_forget.assert_called_once()


def test_rerun_independent_drives(tmp_path, monkeypatch, run_batch_checks_inline):
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    ready = tmp_path / "ready.wav"
    ready.touch()
    failed, first = TranscriptionTask("offline.wav"), TranscriptionTask(str(ready))
    failed.status, first.status = "error", "finished"
    paused = TranscriptionTask("offline.wav")
    paused.status = "paused"
    app.queue = [failed, first, paused]
    app.log, app.refresh, app._locate_task_file = Mock(), Mock(), Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=lambda _: True)
    pending = []
    app._run_input_check = lambda work, done: pending.append(lambda: done(work()))
    split = ui.os.path.splitdrive
    monkeypatch.setattr(ui.os.path, "splitdrive", lambda p: ("remote", p) if p == "offline.wav" else split(p))
    app._bulk_rerun(list(app.queue))
    assert len(pending) == 2
    pending[1]()
    assert [t.file_path for t in app.queue if t.status == "waiting"] == [str(ready)]
    pending[0]()
    pending[2]()
    app._locate_task_file.assert_not_called()
