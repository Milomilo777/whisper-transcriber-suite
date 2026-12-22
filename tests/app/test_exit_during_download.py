"""Closing the app while a download is between two processes starts nothing more."""
from __future__ import annotations

import sys
from unittest.mock import Mock

import pytest

from app import app as app_module
from app.app import App
from app.services import download_service as ds
from core.history import HistoryDB
from tests.core.test_downloads_keep_user_files import (  # noqa: F401 - env is a fixture
    FAKE, _events, _names, _runs, _task, env,
)
from tests.core.test_worker_lifecycle_c251b import _app


@pytest.fixture
def closing(env, tmp_path, monkeypatch):  # noqa: F811
    """(service, folder, log, app): on_exit works on this app, yt-dlp is the stand-in."""
    svc, folder, log = env
    monkeypatch.setattr(app_module, "live_save_before_exit", lambda app: True)
    monkeypatch.setattr(app_module, "stop_live_session", Mock())
    monkeypatch.setattr(app_module, "stop_voice_clone_worker", Mock())
    monkeypatch.setattr(app_module.messagebox, "askyesno", Mock(return_value=True))
    app = _app(
        _exit_from_tray=True, tray=None, _folder_watcher=None, history=HistoryDB(tmp_path / "history.db"),
        withdraw=Mock(), destroy=Mock(), _save_window_geometry=Mock(), _shutdown_server_on_exit=Mock(),
        transcription_service=Mock(), download_queue=[], download_current=None,
        download_events=svc.app.download_events, yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "",
    )
    svc.app = app
    app.download_service = svc
    monkeypatch.setattr(svc, "maybe_update_yt_dlp", lambda _task: None)
    build = svc.build_download_command
    monkeypatch.setattr(svc, "build_download_command",
                        lambda *a, **k: [sys.executable, str(FAKE), *build(*a, **k)[1:]])
    return svc, folder, log, app


def _start(app, task):
    task.status = "running"
    app.download_queue.append(task)
    app.download_current = task


def _exit_when_process_starts(monkeypatch, app, number):
    """Close the app while the run's *number*-th process works."""
    register, seen = ds._register_media_process, []

    def registered(task, process, generation):
        register(task, process, generation)
        seen.append(process)
        if len(seen) == number:
            App.on_exit(app)

    monkeypatch.setattr(ds, "_register_media_process", registered)
    return seen


@pytest.mark.parametrize("mode, output", [("Audio", "mp3"), ("Audio and video", "mp4")])
def test_exit_during_the_plan_pass_does_not_start_the_transfer(closing, monkeypatch, mode, output):
    svc, folder, log, app = closing
    task = _task(folder, mode=mode, output=output)
    _start(app, task)
    seen = _exit_when_process_starts(monkeypatch, app, 1)
    svc._run_task(task)
    app.destroy.assert_called_once()
    assert len(seen) == 1 and seen[0].poll() is not None
    assert "real" not in _runs(log) and _names(folder) == []


def test_exit_during_the_transfer_keeps_the_partial_file_and_starts_nothing(closing, monkeypatch):
    svc, folder, log, app = closing
    monkeypatch.setenv("FAKE_YTDLP_SLOW", "60")
    task = _task(folder, mode="Audio and video", output="mp4")
    partial = folder / "Title A.mp4.part"
    _start(app, task)
    register = ds._register_media_process
    seen = []

    def registered(t, process, generation):
        register(t, process, generation)
        seen.append(process)
        if len(seen) == 2:
            partial.write_bytes(b"first half")       # what the transfer has written so far
            App.on_exit(app)

    monkeypatch.setattr(ds, "_register_media_process", registered)
    svc._run_task(task)
    assert len(seen) == 2 and all(p.poll() is not None for p in seen)
    assert partial.read_bytes() == b"first half"
    assert not [e for e in _events(svc) if e[0] == "done"]           # not reported as cancelled


def test_a_task_marked_closing_registers_no_surviving_process():
    """The exit's list of processes was taken just before this one started."""
    import subprocess

    task = _task(FAKE.parent)
    task.app_closing = True
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    ds._register_media_process(task, process, None)
    try:
        assert process.wait(timeout=10) is not None
    finally:
        process.kill()


def test_a_transfer_that_finished_before_the_exit_is_still_recorded(closing):
    svc, folder, _log, app = closing
    task = _task(folder)
    task._run_generation = 1
    _start(app, task)
    svc._start_history(task)
    task.app_closing = True                          # the exit began, the history is still open
    movie = folder / "Title A.mp3"
    movie.write_bytes(b"complete")
    svc._post_terminal("done_full", task, {"status": "finished", "saved_path": str(movie)}, 1)
    row, = app.history.list_downloads()
    assert (row["status"], row["output_paths"]) == ("finished", [str(movie)])
