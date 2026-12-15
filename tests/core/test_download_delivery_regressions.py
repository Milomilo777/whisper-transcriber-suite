"""Windowless regressions for download startup and delivery."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds


@pytest.fixture
def service(tmp_path, monkeypatch):
    app = SimpleNamespace(
        app_config={"auto_transcribe_after_download": True},
        download_events=Queue(), download_current=None, entry_file=__file__,
        yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "",
        history=SimpleNamespace(finish_download=Mock(return_value=False)),
        log=Mock(), enqueue_transcription_from_download=Mock(),
        refresh_download_queue=Mock(), after=Mock(),
    )
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", Mock())
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    task = VideoDownloadTask("https://example.test/video", str(tmp_path), "Video", {}, title="Clip")
    task.status = "running"
    task.history_id = 7
    task._run_generation = 1
    return service, task


@pytest.mark.parametrize("announced", [True, False])
def test_completion_without_a_file_records_an_error(service, tmp_path, announced):
    svc, task = service
    svc.app.history.finish_download.return_value = True
    saved = str(tmp_path / "Clip.mp4") if announced else None
    svc._finish(task, "finished", saved)
    assert task.status == "error" and task.saved_path is None and task.progress < 100
    svc.app.enqueue_transcription_from_download.assert_not_called()
    row = svc.app.history.finish_download.call_args.kwargs
    assert row["status"] == "error" and row["output_paths"] == []
    assert "could not be found" in row["error"]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_missing_download_explains_the_result_in_the_ui_language(service, monkeypatch, ambiguous):
    from app import i18n
    from tests.app.i18n_walk import is_pseudo_marked

    svc, task = service
    task.make_subbed_video = True
    svc.app.history.finish_download.return_value = True
    monkeypatch.setattr(svc, "_find_recovered_path", lambda *_: (None, ambiguous))
    language = i18n.current_language()
    try:
        i18n.set_language(i18n.PSEUDO_LOCALE)
        svc._finish(task, "finished", None)
    finally:
        i18n.set_language(language)
    messages = [call.args[0] for call in svc.app.log.call_args_list]
    assert len(messages) == 2 and all(is_pseudo_marked(line) for line in messages)
    assert task.status == "error"


def test_missing_caption_export_does_not_recover_a_media_file(service, tmp_path):
    svc, task = service
    task.caption_only = True
    (tmp_path / "Clip.mp4").write_bytes(b"unrelated media")
    svc._finish(task, "finished", str(tmp_path / "Clip.txt"))
    assert task.status == "error" and task.saved_path is None
    assert svc.app.history.finish_download.call_args.kwargs["output_paths"] == []


@pytest.mark.parametrize("owned", [False, True])
def test_recovery_only_accepts_tracked_files_present_before_download(service, tmp_path, monkeypatch, owned):
    svc, task = service
    old = tmp_path / "Clip.mp4"
    old.write_bytes(b"existing download")
    if owned:
        task.created_paths = [str(old)]
    svc.app.history.finish_download.return_value = True
    monkeypatch.setattr(svc, "_plan_pass", lambda *_: None)
    monkeypatch.setattr(ds.subprocess, "Popen",
                        lambda *_a, **_kw: SimpleNamespace(stdout=iter(()), wait=lambda: 0))

    rc, _, _, saved_path, _ = svc._run_media_process(task, svc.build_download_command(task), 1)
    assert rc == 0 and saved_path is None
    svc._finish(task, "finished", saved_path)

    if owned:
        assert task.status == "transcribing" and task.saved_path == str(old)
        svc.app.enqueue_transcription_from_download.assert_called_once_with(
            str(old), task.detected_language, source_download=task,
        )
    else:
        assert task.status == "error" and task.saved_path is None
        svc.app.enqueue_transcription_from_download.assert_not_called()
    assert old.read_bytes() == b"existing download"


def test_media_download_keeps_local_write_timestamp(service):
    svc, task = service
    assert "--no-mtime" in svc.build_download_command(task)


@pytest.mark.parametrize("resuming", [False, True])
def test_already_downloaded_requires_the_original_file(service, tmp_path, monkeypatch, resuming):
    svc, task = service
    path = tmp_path / "Clip.mp4"
    if resuming:
        path.write_bytes(b"our download")
        task.completed_media = {ds.download_guard.norm(str(path)): ds._media_stamp(str(path))}
    monkeypatch.setattr(svc, "_plan_pass", lambda *_: None)
    monkeypatch.setattr(ds, "kill_download_tree", Mock())

    def launch(*args, **kwargs):
        path.write_bytes(b"a different recording")
        return SimpleNamespace(stdout=iter([f"[download] {path} has already been downloaded"]), wait=lambda: 0)

    monkeypatch.setattr(ds.subprocess, "Popen", launch)
    with pytest.raises(ds.DownloadRefused):
        svc._run_media_process(task, ["yt-dlp", "--", task.url], 1)
    assert path.read_bytes() == b"a different recording"
    svc.app.enqueue_transcription_from_download.assert_not_called()


def test_reused_file_replaced_during_wait_cannot_refresh_its_identity(service, tmp_path, monkeypatch):
    svc, task = service
    path = tmp_path / "Clip.mp4"
    path.write_bytes(b"original")
    key = ds.download_guard.norm(str(path))
    original = ds._media_stamp(str(path))
    task.completed_media = {key: original}
    monkeypatch.setattr(svc, "_plan_pass", lambda *_: None)

    def wait():
        path.write_bytes(b"different recording during wait")
        return 0

    line = f"[download] {path} has already been downloaded"
    proc = SimpleNamespace(stdout=iter([line]), wait=wait)
    monkeypatch.setattr(ds.subprocess, "Popen", lambda *args, **kwargs: proc)
    with pytest.raises(ds.DownloadRefused):
        svc._run_media_process(task, ["yt-dlp", "--", task.url], 1)
    assert task.completed_media[key] == original
    assert str(path) not in task.created_paths
    assert path.read_bytes() == b"different recording during wait"


def test_replaced_download_before_delivery_is_not_transcribed(service, tmp_path, monkeypatch):
    svc, task = service
    path = tmp_path / "Clip.mp4"
    monkeypatch.setattr(svc, "_plan_pass", lambda *_: None)

    def launch(*args, **kwargs):
        path.write_bytes(b"ours")
        return SimpleNamespace(stdout=iter([f"[download] Destination: {path}"]), wait=lambda: 0)

    monkeypatch.setattr(ds.subprocess, "Popen", launch)
    rc, _, _, saved, _ = svc._run_media_process(task, ["yt-dlp", "--", task.url], 1)
    assert rc == 0 and saved == str(path)
    path.write_bytes(b"restored in the meantime")
    svc._finish(task, "finished", saved)
    assert task.status == "error" and task.saved_path is None
    svc.app.enqueue_transcription_from_download.assert_not_called()
    row = svc.app.history.finish_download.call_args.kwargs
    assert row["status"] == "error" and row["output_paths"] == []


@pytest.mark.parametrize("announced", [True, False])
def test_restored_download_is_never_recorded_as_success_before_poll(service, tmp_path, announced):
    svc, task = service
    path = tmp_path / "Clip.mp4"
    path.write_bytes(b"our download")
    task.completed_media = {ds.download_guard.norm(str(path)): ds._media_stamp(str(path))}
    path.write_bytes(b"restored movie")
    svc.app.history.finish_download.return_value = True
    payload = {"status": "finished", "saved_path": str(path) if announced else None}
    svc._post_terminal("done_full", task, payload, 1)
    row = svc.app.history.finish_download.call_args.kwargs
    assert row["status"] == "error" and row["output_paths"] == []
    svc.poll()
    assert task.status == "error" and task.saved_path is None
    svc.app.enqueue_transcription_from_download.assert_not_called()


def test_offline_refusal_before_history_start_skips_row_zero(service, monkeypatch):
    svc, task = service
    task.history_id = 0
    monkeypatch.setattr(ds.offline, "is_offline", lambda: True)
    svc._run_task(task)
    svc.poll()
    assert task.status == "error"
    svc.app.history.finish_download.assert_not_called()
    assert all("history record update failed" not in str(call) for call in svc.app.log.call_args_list)


def test_history_start_failure_still_surfaces_broken_history(service):
    svc, task = service
    task.history_id = 0
    svc.app.history.insert_download = Mock(side_effect=OSError("database unavailable"))
    svc._start_history(task)
    assert not svc._finish_history(task, "error", [])
    assert "history record update failed" in svc.app.log.call_args.args[0]


@pytest.mark.parametrize("phase", ["plan", "media"])
@pytest.mark.parametrize("stop", ["cancel", "pause", "resume"])
def test_stop_during_spawn_ends_only_that_launch(service, monkeypatch, phase, stop):
    svc, task = service
    newer = object()
    proc = SimpleNamespace(
        returncode=1, stdout=iter(()), communicate=lambda **_: ("", ""), wait=lambda: 1,
    )

    def spawn(*_args, **_kwargs):
        if stop == "cancel":
            task.cancelled = True
        elif stop == "pause":
            task.paused = True
        else:
            task._run_generation = 2
            task.process = newer
        return proc

    kill = Mock()
    monkeypatch.setattr(ds.subprocess, "Popen", spawn)
    monkeypatch.setattr(ds, "kill_download_tree", kill)
    command = svc.build_download_command(task)
    if phase == "media":
        monkeypatch.setattr(svc, "_plan_pass", lambda *a, **kw: None)
    svc._run_media_locked(task, command, 1)
    kill.assert_called_once()
    assert kill.call_args.args == (proc,)
    assert task.process is (newer if stop == "resume" else None)


@pytest.mark.parametrize("phase", ["plan", "media"])
def test_stop_in_prelaunch_work_skips_spawn(service, monkeypatch, phase):
    svc, task = service
    spawn = Mock(side_effect=AssertionError("Stopped run started"))
    monkeypatch.setattr(ds.subprocess, "Popen", spawn)
    command = svc.build_download_command(task)
    if phase == "plan":
        plan = ds.download_guard.plan_command

        def cancel_during_plan_command(command):
            task.cancelled = True
            return plan(command)

        monkeypatch.setattr(ds.download_guard, "plan_command", cancel_during_plan_command)
    else:
        monkeypatch.setattr(svc, "_plan_pass", lambda *a, **kw: None)

        def stop_while_listing(_folder):
            task.cancelled = True
            return frozenset()

        monkeypatch.setattr(ds, "_listing", stop_while_listing)
    svc._run_media_locked(task, command, 1)
    spawn.assert_not_called()


@pytest.mark.parametrize("cookie_retry", [False, True])
def test_stale_media_phase_cannot_adopt_the_resumed_generation(service, monkeypatch, cookie_retry):
    svc, task = service
    if cookie_retry:
        svc.app.app_config["cookies_from_browser"] = "chrome"
    build_command = svc.build_download_command
    reached = []

    def build(task, *, force_no_cookies=False):
        if not cookie_retry or force_no_cookies:
            task._run_generation = 2
        return build_command(task, force_no_cookies=force_no_cookies)

    def run_locked(task, command, generation):
        if not ds._stop_requested(task, generation):
            reached.append(generation)
        return 1, "Could not copy Chrome cookie database", "", None, False

    monkeypatch.setattr(svc, "build_download_command", build)
    monkeypatch.setattr(svc, "_run_media_locked", run_locked)
    svc._media_phase(task, 1)
    assert reached == ([1] if cookie_retry else [])
