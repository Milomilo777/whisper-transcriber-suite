"""Desktop model changes must not strand the next file or hide a stopped draft."""
from unittest.mock import Mock

import pytest

from app import app as ui
from app.domain.draft_text import plain_text
from app.services import transcription_service as ts
from core import model_manager, task_settings
from core.task import TranscriptionTask
from tests.core.test_model_selector import _Svc, _Var
from tests.core.test_worker_lifecycle_c251b import _app, _svc


def desktop(monkeypatch, slug="small", answer=True):
    app = _app(app_config={"whisper_model": "tiny", "model": model_manager.MODEL_REGISTRY["tiny"]},
               pb={}, nb=Mock(), t2=None, _same_job_active=lambda t: False, log=Mock(),
               _confirm_backend_switch=None, transcription_service=_Svc(busy=True),
               transcribe_model_var=_Var("Next"), _transcribe_model_label_to_slug={"Tiny": "tiny", "Next": slug},
               _refresh_model_status=Mock(), _sync_translate_option=Mock(),
               _refresh_language_model_hint=Mock(), _refresh_accuracy_row=Mock())
    app._confirm_backend_switch = lambda **kw: ui.App._confirm_backend_switch(app, **kw)
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *a, **kw: answer)
    monkeypatch.setattr(ui, "save_config", Mock())
    return app


@pytest.mark.parametrize("single", [False, True])
def test_yes_moves_only_waiting_desktop_files(monkeypatch, single):
    app = desktop(monkeypatch)
    running, waiting, fixed = [TranscriptionTask(name) for name in ("one.wav", "گفت‌وگو.wav", "二.wav")]
    waiting.language = "fa"
    if single:
        monkeypatch.setattr(ui.App, "_needs_model_download", lambda app: False)
        monkeypatch.setattr(ui, "_offer_saved_parts", Mock())
        monkeypatch.setattr(ui, "_set_aside_silent_files", lambda app, tasks: tasks)
        monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", lambda app, task: True)
        monkeypatch.setattr(ui.App, "_show_queued_job", Mock())
        app._ensure_transcribe_ready = lambda: True
        ui.App._enqueue_checked_file(app, waiting)
    ui.App._commit_checked_batch(app, [running] if single else [running, waiting], ui._model_selection(app))
    ui._queue_approved(app, fixed)
    running.status = "running"
    previous = running.queue_selection
    ui.App._on_model_selected(app)
    assert running.queue_selection == fixed.queue_selection == previous
    assert waiting.queue_selection == task_settings.model_selection(app.app_config) != previous
    assert waiting.language == "fa"


@pytest.mark.parametrize("case", ["no", "save", "english", "cloud", "resume", "options", "drift"])
def test_no_blanket_reapproval(monkeypatch, case):
    app = desktop(monkeypatch, "small.en" if case == "english" else "small", answer=case != "no")
    if case == "cloud":
        app.app_config["transcribe_backend"] = "cloud_stt"
    if case == "save":
        ui.save_config.side_effect = OSError("full")
    task = TranscriptionTask("語音.wav")
    task.language = "zh"
    task.resume = case == "resume"
    if case == "options":
        task.task_settings = {}
    ui.App._commit_checked_batch(app, [task], ui._model_selection(app))
    if case == "drift":
        task.queue_selection = "another approval"
    before = task.queue_selection
    ui.App._on_model_selected(app)
    assert task.queue_selection == before
    if case in ("no", "save"):
        assert app.app_config["whisper_model"] == "tiny"
        assert app.transcription_service.stop_all_calls == 0


def stopped(monkeypatch, path):
    app = desktop(monkeypatch)
    app.transcription_service = _svc(app)
    app.transcription_service.ensure_worker_ready = Mock(return_value=True)
    app._active_dup_in_queue = lambda path: False
    app._task_has_checkpoint = lambda task: ui.App._task_has_checkpoint(app, task)
    old = TranscriptionTask(str(path))
    ui._queue_approved(app, old)
    old.status, old.progress, old.cancelled = "cancelled", 71, True
    old.draft_cues = [(0., 1., "گفت‌وگو"), (1., 2., "二")]
    old.resume_checkpoint_id = "a" * 32
    return app, old


@pytest.mark.parametrize("complete", [True, False])
def test_check_only_known_incomplete_model_before_loading(monkeypatch, tmp_path, complete):
    app, old = stopped(monkeypatch, tmp_path / "one.wav")
    name = app.app_config["model"]["name"]
    data = dict(resume_id=old.resume_checkpoint_id, backend="faster_whisper", model_name=name,
                transcription_completed=complete)
    monkeypatch.setattr("core._checkpoint.load_owned_checkpoint", lambda *a: data)
    ts.TranscriptionService._adopt_owned_checkpoint(old)
    app.transcription_service.stop_all = Mock()
    ui.App._on_model_selected(app)
    ui.App.resume_task(app, old)
    if complete:
        assert app.queue[0].resume and app.queue[0] is not old
    else:
        app.transcription_service.ensure_worker_ready.assert_not_called()
        assert app.queue == [old] and old.progress == 71
        from app.widgets.tabs import queue_failure_line
        assert "Choose Re-run" in queue_failure_line([old])
        assert name in str(app.log.call_args) and "Choose Re-run" in str(app.log.call_args)


@pytest.mark.parametrize("failure", ["dispatch", "worker", "newer", "shorter", "success", "error row"])
def test_failed_resume_keeps_readable_lines_and_reason(monkeypatch, tmp_path, failure):
    path = tmp_path / "درس‌یک.wav"
    path.touch()
    app, old = stopped(monkeypatch, path)
    if failure == "error row":
        old.status, old.cancelled = "error", False
    ui.App.resume_task(app, old)
    (job,) = app.queue
    assert job is not old and job.resume
    service = app.transcription_service
    service.start_worker()
    worker = app.workers[0]
    worker["ready"] = True
    service._dispatch_command_async = service._post_usage_stats = service._run_finish_hooks = Mock()
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    if failure == "dispatch":
        job.queue_selection = "stale"
    service.dispatch_waiting()
    if failure != "dispatch":
        assert job.status == "running"
        if failure == "success":
            service.finish_task(worker)
            assert job.status == "finished" and not job.draft_cues and job.resume_draft is None
            return
        if failure == "newer":
            job.draft_cues = old.draft_cues + [(2., 3., "three")]
            job.progress = 87
        if failure == "shorter":
            job.draft_cues = old.draft_cues[:1]
        job.status, job.error_reason = "error", "The saved checkpoint could not be resumed."
        service.finish_task(worker, keep_status=True)
    from app.widgets.tabs import queue_failure_line
    assert job.error_reason and queue_failure_line([job]) == job.error_reason
    if failure == "newer":
        assert plain_text(job).endswith("three") and job.progress == 87
    else:
        assert (job.status, job.progress) == ("error", 71)
        assert plain_text(job) == "گفت‌وگو\n二"


@pytest.mark.parametrize("stage", ["waiting", "running", "no lines", "same length", "more progress"])
def test_resume_stopped_before_replay_keeps_previous_progress(monkeypatch, tmp_path, stage):
    app, old = stopped(monkeypatch, tmp_path / "中文.wav")
    if stage == "no lines":
        old.draft_cues = []
    ui.App.resume_task(app, old)
    job, = app.queue
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    if stage == "waiting":
        app._release_waiting_download = Mock()
        monkeypatch.setattr(ui.App, "_star_queue_end", Mock())
        ui.App.cancel(app, job)
    else:
        svc = app.transcription_service
        svc._post_usage_stats = Mock()
        job.status = "error" if stage != "running" else "cancelled"
        job.cancelled = stage == "running"
        if stage == "more progress":
            job.progress = 84
        if stage == "same length":
            job.draft_cues = list(old.draft_cues)
        svc.finish_task({"task": job}, keep_status=True)
    cancelled = stage in ("waiting", "running")
    assert job.status == ("cancelled" if cancelled else "error") and job.cancelled == cancelled
    assert job.progress == (84 if stage == "more progress" else 71)
    assert plain_text(job) == plain_text(old)
    assert job.resume_draft is None


def test_save_stopped_draft_does_not_overwrite(monkeypatch, tmp_path):
    from app.widgets import read_along

    app, old = stopped(monkeypatch, tmp_path / "中文.wav")
    path = tmp_path / "درس‌یک.txt"
    window = Mock(job=old)
    monkeypatch.setattr(read_along, "notify", Mock())
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", Mock(return_value=str(path)))
    read_along.ReadAlongWindow.save_as(window)
    assert path.read_bytes() == plain_text(old).encode()
    old.draft_cues = [(0., 1., "other")]
    read_along.ReadAlongWindow.save_as(window)
    assert path.read_text(encoding="utf-8") == "گفت‌وگو\n二"
    assert read_along.notify.call_args.args[-1] == "warning"
    assert "already exists" in read_along.notify.call_args.args[1]


@pytest.mark.parametrize("sample", [False, True])
def test_files_added_before_model_download_follow_only_the_main_picker(monkeypatch, sample):
    app = desktop(monkeypatch)
    app.history = None
    app.model_setup_running = False
    monkeypatch.setattr(ui.App, "_continue_model_waits", Mock())
    task = TranscriptionTask("ไทย.wav")
    before = task_settings.model_selection(app.app_config)
    ui.App._save_model_waits(app, [task], before, "tiny", sample, False)
    assert task.status == "paused"
    task.status, task.waiting_model, task.queue_selection = "waiting", "", before
    ui.App._on_model_selected(app)
    assert (task.queue_selection == before) is sample



@pytest.mark.parametrize("source,target", [
    ("tiny", "kotoba-whisper-v2.0"), ("kotoba-whisper-v2.0", "small"),
    ("tiny", "external"), ("tiny", "small.en"), ("tiny.en", "small"),
])
def test_language_specific_or_unknown_model_is_not_general(monkeypatch, source, target):
    app = desktop(monkeypatch, target)
    app.app_config.update(whisper_model=source, model=model_manager.MODEL_REGISTRY[source],
                          model_catalog={"external": {"name": "custom", "hf_repo": "test/custom"}})
    task = TranscriptionTask("فارسی.wav")
    task.language = "fa"
    ui.App._commit_checked_batch(app, [task], ui._model_selection(app))
    old = task.queue_selection
    ui.App._on_model_selected(app)
    assert app.app_config["whisper_model"] == target
    assert task.queue_selection == old


def test_resume_rejected_in_queue_retains_model_hint_until_dispatch(monkeypatch, tmp_path):
    path = tmp_path / "پیش‌نویس.wav"
    path.touch()
    app, old = stopped(monkeypatch, path)
    old.partial_model = app.app_config["model"]["name"]
    svc = app.transcription_service
    svc._dispatch_command_async = Mock()
    ui.App.resume_task(app, old)
    job, = app.queue
    svc.start_worker()
    app.workers[0]["ready"] = True
    app.app_config["model"] = model_manager.MODEL_REGISTRY["small"]
    svc.dispatch_waiting()
    assert job.status == "error"
    reason = job.error_reason
    ui.App.resume_task(app, job)
    assert job.error_reason == reason
    assert app.queue == [job] and job.partial_model == old.partial_model
    app.app_config["model"] = model_manager.MODEL_REGISTRY["tiny"]
    ui.App.resume_task(app, job)
    svc.dispatch_waiting()
    new, = app.queue
    assert new.status == "running" and not new.partial_model


def test_only_matching_entries_of_bulk_resume_reach_worker(monkeypatch, tmp_path):
    app, old = stopped(monkeypatch, tmp_path / "first.wav")
    old.partial_model = "faster-whisper-small"
    other = TranscriptionTask(str(tmp_path / "second.wav"))
    other.status = "cancelled"
    other.resume_checkpoint_id = "2" * 32
    other.partial_model = "faster-whisper-tiny"
    app.queue.append(other)
    ui.App._bulk_resume(app, [old, other])
    assert app.queue[0] is old and len(app.queue) == 2
    assert app.queue[1].resume_from_checkpoint == other.resume_checkpoint_id


def test_catalog_override_is_not_a_general_model(monkeypatch):
    app = desktop(monkeypatch)
    app.app_config["model_catalog"] = {"small": {"name": "restricted", "hf_repo": "test/custom"}}
    task = TranscriptionTask("درس.wav")
    ui.App._commit_checked_batch(app, [task], ui._model_selection(app))
    before = task.queue_selection
    ui.App._on_model_selected(app)
    assert task.queue_selection == before


@pytest.mark.parametrize("restriction", [{"english_only": True}, {"language": "zh"}])
def test_catalog_restriction_even_with_same_repository(monkeypatch, restriction):
    app = desktop(monkeypatch)
    app.app_config["model_catalog"] = {"small": {**model_manager.resolve_model_entry("small"), **restriction}}
    task = TranscriptionTask("عربي.wav")
    ui.App._commit_checked_batch(app, [task], ui._model_selection(app))
    before = task.queue_selection
    ui.App._on_model_selected(app)
    assert task.queue_selection == before


def test_longer_replay_before_progress_does_not_reset_percent(monkeypatch, tmp_path):
    app, old = stopped(monkeypatch, tmp_path / "bài.wav")
    ui.App.resume_task(app, old)
    job, = app.queue
    job.draft_cues = old.draft_cues + [(2., 3., "bài")]
    job.status = "error"
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    app.transcription_service._post_usage_stats = Mock()
    app.transcription_service.finish_task({"task": job}, keep_status=True)
    assert job.progress == 71 and plain_text(job).endswith("bài")


@pytest.mark.parametrize("source,restriction", [
    ("small", {"hf_repo": "test/custom"}), ("small", {"name": "restricted"}),
    ("tiny.en", {"english_only": False}), ("kotoba-whisper-v2.0", {"language": ""}),
])
def test_overrides_cannot_make_a_new_general_model(source, restriction):
    cfg = {"model_catalog": {source: {**model_manager.resolve_model_entry(source), **restriction}}}
    assert not model_manager.general_whisper_model(cfg, source)


@pytest.mark.parametrize("backend,status", [("nvidia_asr", "cancelled"), ("faster_whisper", "error")])
def test_mismatch_preflight_is_limited_to_cancelled_whisper_jobs(monkeypatch, tmp_path, backend, status):
    app, old = stopped(monkeypatch, tmp_path / "ไทย.wav")
    app.app_config["transcribe_backend"] = backend
    old.status = status
    old.partial_model = "other"
    ui.App.resume_task(app, old)
    assert app.queue[0].resume


def test_other_engine_does_not_adopt_whisper_hint(monkeypatch, tmp_path):
    app, old = stopped(monkeypatch, tmp_path / "ไทย.wav")
    data = dict(resume_id=old.resume_checkpoint_id, backend="nvidia_asr", model_name="other")
    monkeypatch.setattr("core._checkpoint.load_owned_checkpoint", lambda *a: data)
    ts.TranscriptionService._adopt_owned_checkpoint(old)
    assert not old.partial_model


def test_non_whisper_engine_does_not_update_approval(monkeypatch):
    app = desktop(monkeypatch)
    app.app_config["transcribe_backend"] = "transformers"
    task = TranscriptionTask("bài.wav")
    ui.App._commit_checked_batch(app, [task], ui._model_selection(app))
    before = task.queue_selection
    ui.App._on_model_selected(app)
    assert task_settings.model_selection(app.app_config) != before == task.queue_selection


def test_save_dialog_keeps_the_visible_snapshot(monkeypatch, tmp_path):
    from app.widgets import read_along

    app, old = stopped(monkeypatch, tmp_path / "中文.wav")
    window = Mock(job=old)
    notify = Mock()
    monkeypatch.setattr(read_along, "notify", notify)
    path = tmp_path / "درس‌یک.txt"

    def pick(**kwargs):
        old.draft_cues = []
        return str(path.with_suffix(""))

    picker = Mock(side_effect=pick)
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", picker)
    read_along.ReadAlongWindow.save_as(window)
    assert path.read_text(encoding="utf-8") == "گفت‌وگو\n二"
    assert notify.call_args.args[-1] == "success"
    read_along.ReadAlongWindow.save_as(window)
    picker.assert_called_once()
    old.draft_cues = [(0., 1., "again")]
    picker.side_effect = None
    picker.return_value = ""
    read_along.ReadAlongWindow.save_as(window)
    notify.assert_called_once()
    picker.return_value = str(tmp_path / "missing" / "file.txt")
    read_along.ReadAlongWindow.save_as(window)
    assert notify.call_args.args[-1] == "warning"


def test_two_memory_failures_keep_resume_and_draft(monkeypatch, tmp_path):
    from app.widgets import tabs

    path = tmp_path / "درس‌یک.wav"
    path.write_bytes(b"x" * 100)
    app, row = stopped(monkeypatch, path)
    app.app_config.update(whisper_model="large-v3", model=model_manager.MODEL_REGISTRY["large-v3"])
    svc = app.transcription_service
    svc._dispatch_command_async = svc._post_usage_stats = svc._run_finish_hooks = Mock()
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    monkeypatch.setattr("core._checkpoint.load_selected_checkpoint",
                        lambda path, key: {"resume_id": key} if key == "a" * 32 else None)
    for _ in range(2):
        ui.App.resume_task(app, row)
        job, = app.queue
        assert job is not row
        svc.start_worker()
        worker = app.workers[-1]
        worker.update(ready=True, model_name="faster-whisper-large-v3", spawn_backend="faster_whisper")
        svc.dispatch_waiting()
        assert job.status == "running"
        app.worker_events.put(dict(event="worker_exit", return_code=-9, _pid=getattr(worker["process"], "pid", None),
                                   _worker_id=worker["id"], _token=worker["token"], _killed_for_memory=True))
        svc._poll_once()
        assert job.status == "error" and not job.cancelled and ts.is_memory_failure(job)
        assert ts.plan_smaller_model_retry(job, app.app_config)
        assert tabs.can_resume(job) and "71%" in tabs.queue_status_cell(job)
        assert "71%" in tabs.transcribe_job(str(path), [job])[1]
        assert tabs.show_transcribe_resume(job)
        assert plain_text(job) == "گفت‌وگو\n二"
        row = job
    row.resume = False
    assert "71%" not in tabs.queue_status_cell(row) and not tabs.show_transcribe_resume(row)
    row.resume, row.resume_checkpoint_id = True, ""
    assert not tabs.show_transcribe_resume(row)


@pytest.mark.parametrize("language", ["fa", "zh-Hans", "fr"])
def test_resume_refusal_on_display(monkeypatch, tmp_path, language):
    from app import i18n
    from app.widgets.tabs import queue_failure_line
    from core.task import RESUME_REFUSED

    app, row = stopped(monkeypatch, tmp_path / "中文.wav")
    row.partial_model = "other"
    previous = i18n.current_language()
    try:
        i18n.set_language(language)
        ui.App.resume_task(app, row)
        expected = i18n.translate(RESUME_REFUSED)
        assert expected != RESUME_REFUSED and expected in app.log.call_args.args[0].shown
        for row.status in ("cancelled", "error"):
            assert row.error_reason == RESUME_REFUSED
            assert queue_failure_line([row]) == expected
        row.error_reason = stored = ts.failure_reason(row.file_path, RESUME_REFUSED)
        # As the person reads it: on Linux a right-to-left line is shaped as a whole.
        read = i18n.plain(expected)
        assert read in i18n.plain(queue_failure_line([row]))
        line = ts._failed_line(row, RESUME_REFUSED)
        assert read in i18n.plain(line.person) and read in i18n.plain(line.shown)
        assert row.error_reason == stored and RESUME_REFUSED in i18n.plain(stored)
        row.error_reason = "Other failure"
        assert queue_failure_line([row]) == row.error_reason
    finally:
        i18n.set_language(previous)


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_picker_model_waits_then_returns_to_installed_folder(monkeypatch, tmp_path, legacy):
    app = desktop(monkeypatch, "base")
    folder = tmp_path / "مدل‌من"
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"installed")
    app.app_config.update(hub_folder=str(tmp_path), model_path=str(folder))
    if legacy:
        app.app_config.pop("model")
    app.model_setup_running = False
    app._model_bytes_present = lambda: ui.App._model_bytes_present(app)
    app._needs_model_download = lambda: ui.App._needs_model_download(app)
    jobs = [TranscriptionTask(str(tmp_path / name)) for name in ("درس‌یک.wav", "二.wav", "one.wav")]
    ui.App._commit_checked_batch(app, jobs, ui._model_selection(app))
    service = _svc(app)
    ui.App._on_model_selected(app)
    assert app._needs_model_download()
    app.log.reset_mock()
    for _ in range(3):
        service.dispatch_waiting()
    assert not app.workers and all(t.status == "waiting" for t in jobs)
    app.log.assert_called_once()
    app.transcribe_model_var.set("Tiny")
    ui.App._on_model_selected(app)
    assert app.app_config["model_path"] == str(folder)
    assert not app._needs_model_download()
    service.dispatch_waiting()
    assert app.workers
    assert all(t.queue_selection == task_settings.model_selection(app.app_config) for t in jobs)
    app.workers[0]["ready"] = True
    service._dispatch_command_async = Mock()
    service.dispatch_waiting()
    assert jobs[0].status == "running"


def test_retired_loader_cannot_spend_new_selection_retries(monkeypatch):
    app = desktop(monkeypatch)
    app.model_setup_running = False
    app.queue = [TranscriptionTask("one.wav")]
    service = _svc(app)
    for _ in range(2):
        service.start_worker()
        w = app.workers[-1]
        waiter = Mock()
        service._add_load_waiter(w["id"], waiter, None)
        service._stop_target(w, w["process"])
        app.worker_events.put({"event": "startup_error", "_token": w["token"]})
        service.poll()
        waiter.set.assert_called_once()
        assert not getattr(app, "_model_setup_scheduled", False)
    assert app.queue[0].status == "waiting"


def test_missing_model_cannot_spawn_beside_sample(monkeypatch):
    app = desktop(monkeypatch)
    app._needs_model_download = lambda: True
    app.queue = [TranscriptionTask("中文.wav")]
    service = _svc(app)
    service.start_worker()
    app.workers[0]["sample_model"] = "tiny"
    service.dispatch_waiting()
    assert len(app.workers) == 1


def test_resume_names_the_way_back(monkeypatch, tmp_path):
    app, row = stopped(monkeypatch, tmp_path / "درس‌یک.wav")
    row.partial_model = "faster-whisper-small"
    ui.App.resume_task(app, row)
    assert "Choose faster-whisper-small to resume" in app.log.call_args.args[0].person
