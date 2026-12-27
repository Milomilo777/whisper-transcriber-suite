"""Drive watched-folder stability timers without Tk or a real download."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app
from tests.app.test_file_input import _watch_app


@pytest.fixture
def watch(tmp_path, monkeypatch):
    ready = []
    ui, timer = _watch_app(ready)
    ui._enqueue_watched_file = app.App._enqueue_watched_file.__get__(ui)
    ui.download_queue = []
    clock = SimpleNamespace(now=0, calls=0)
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: clock.now / 1000))
    due = {}

    def after(ms, fn):
        key = timer.after(ms, fn)
        due[key] = clock.now + ms
        return key

    ui.after = after

    def advance(seconds):
        end = clock.now + seconds * 1000
        while timer.pending:
            key = min(timer.pending, key=due.get)
            if due[key] > end:
                break
            clock.now = due[key]
            timer.pending.pop(key)()
            clock.calls += 1
            assert clock.calls < 300
            while ready:
                ready.pop()()
        clock.now = end
        return [task.file_path for task in ui.queue]

    def add(name):
        path = tmp_path / name
        path.write_bytes(b"media")
        ui._enqueue_watched_file(str(path))
        return path

    return ui, add, advance, clock


def test_download_merge(watch, tmp_path):
    ui, add, advance, clock = watch
    part = tmp_path / "talk.f137.mp4.part"
    part.touch()
    video = part.rename(tmp_path / "talk.f137.mp4")
    video.write_bytes(b"picture")
    ui._enqueue_watched_file(str(video))
    assert advance(240) == []
    audio_part = tmp_path / "talk.f251.webm.part"
    audio_part.touch()
    assert advance(480) == []
    audio_part.unlink()
    audio = add("talk.f251.webm")
    assert advance(660) == []
    temp = add("talk.temp.mp4")
    assert advance(660) == []
    final = temp.rename(tmp_path / "talk.mp4")
    ui._enqueue_watched_file(str(final))
    video.unlink()
    audio.unlink()
    assert advance(4) == [str(final)]
    assert advance(700) == [str(final)]
    count = clock.calls
    advance(120)
    assert clock.calls == count
    assert not ui._watched_downloads


def test_lone_recording(watch):
    ui, add, advance, clock = watch
    path = add("lecture.f12.wav")
    assert advance(300) == []
    ui._enqueue_watched_file(str(path))
    assert advance(299) == []
    assert clock.calls < 30
    assert advance(1) == [str(path)]
    assert advance(600) == [str(path)]


@pytest.mark.parametrize("suffix", [".temp.mp4.part-Frag2", ".part", ".wav.ytdl", ".f22.mp4.part-Frag17", ".temp.mp4", ".f18.mp4"])
def test_sibling(watch, tmp_path, suffix):
    ui, add, advance, clock = watch
    path = add("می‌روم.中文.f12.wav")
    marker = tmp_path / ("می‌روم.中文" + suffix)
    marker.touch()
    (tmp_path / ("می‌روم.中文۲" + suffix)).touch()
    assert advance(650) == []
    marker.unlink()
    (tmp_path / "می‌روم.中文.wav").touch()
    (tmp_path / "می‌روم.中文.part").mkdir()
    (tmp_path / "می‌روم.中文.final.mp4.part").touch()
    assert advance(60) == [str(path)]


def test_running_here(watch, tmp_path):
    ui, add, advance, clock = watch
    path = add("lecture.temp.wav")
    ui._when_worker_ready = Mock(wraps=ui._when_worker_ready)
    task = SimpleNamespace(status="running", folder=str(tmp_path))
    ui.download_queue = [task, SimpleNamespace(status="running", folder=str(tmp_path.parent))]
    assert advance(650) == []
    ui._when_worker_ready.assert_not_called()
    task.status = "done"
    assert advance(60) == [str(path)]


def test_restart_and_change(watch, tmp_path, monkeypatch):
    ui, add, advance, clock = watch
    path = add("lecture.f12.wav")
    assert advance(300) == []
    path.write_bytes(b"longer recording")
    assert advance(200) == []
    gone = add("gone.f12.wav")
    ui._folder_watcher = None
    monkeypatch.setattr(app, "FolderWatcher", Mock())
    ui.app_config.update(watched_folder=str(tmp_path), watched_folder_enabled=False)
    app.App._restart_watched_folder(ui)
    gone.write_bytes(b"replacement while disabled")
    assert advance(100) == []
    ui.app_config["watched_folder_enabled"] = True
    app.App._restart_watched_folder(ui)
    assert advance(299) == []
    assert advance(40) == [str(path)]
    assert not ui._watched_downloads


def test_replacement_while_previous_job_active(watch):
    ui, add, advance, clock = watch
    path = add("lecture.f12.wav")
    assert advance(600) == [str(path)]
    path.write_bytes(b"second version")
    ui._enqueue_watched_file(str(path))
    assert advance(610) == [str(path)]
    ui.queue.clear()
    assert advance(35) == [str(path)]


def test_download_starts_during_load(watch, tmp_path):
    ui, add, advance, clock = watch
    path = add("lecture.f12.wav")
    marker = tmp_path / "lecture.part"
    original = ui._when_worker_ready

    def loading(on_ready, **kwargs):
        marker.touch()
        ui._when_worker_ready = original
        on_ready()

    ui._when_worker_ready = loading
    assert advance(620) == []
    marker.unlink()
    assert advance(45) == [str(path)]


def test_finished_pair(watch):
    ui, add, advance, clock = watch
    paths = [str(add(f"گفت‌وگو.f{i}.wav")) for i in (12, 13)]
    assert advance(700) == []
    assert advance(2900) == paths
    assert not ui._watched_downloads


def test_late_arrival(watch, monkeypatch):
    ui, add, advance, clock = watch
    monkeypatch.setattr(app, "HEADLESS_LOAD_CAP_S", 20)
    ui.transcription_service = SimpleNamespace(ready_workers=lambda: clock.now >= 26000,
                                               model_load_pending=lambda: True)
    ui._when_worker_ready = app.App._when_worker_ready.__get__(ui)
    ui._model_bytes_present = lambda: True
    add("اول.wav")
    assert advance(16) == []
    last = add("次.wav")
    assert advance(20) == [str(last)]
    assert not ui._watched_pending
