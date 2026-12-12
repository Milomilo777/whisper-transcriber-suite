"""Pause during extraction, then restore a different recording before Cancel."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as ds
from core.download_guard import PlannedItem
from tests.core.test_downloads_keep_user_files import _task


@pytest.mark.parametrize("replace", ["paused", "stopping", None])
def test_cancel_keeps_a_restored_source_after_pause(tmp_path, monkeypatch, replace):
    task = _task(tmp_path)
    task.status = "running"
    app = SimpleNamespace(download_events=Queue(), entry_file=__file__,
                          download_queue=[task], download_current=task,
                          refresh_download_queue=Mock(), app_config={})
    service = app.download_service = ds.DownloadService(app)
    source, audio = tmp_path / "Talk.webm", tmp_path / "Talk.mp3"
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    plan = [PlannedItem(str(source), str(audio))]
    monkeypatch.setattr(service, "_plan_pass", lambda *args: plan)

    def lines():
        source.write_bytes(b"download")
        yield f"[download] Destination: {source}"
        audio.write_bytes(b"partial")
        yield f"[ExtractAudio] Destination: {audio}"
        App.pause_download(app, task)
        if replace == "stopping":
            restored.replace(source)

    proc = Mock(stdout=lines())
    proc.poll.return_value = None
    proc.wait.return_value = 1
    monkeypatch.setattr(ds.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr("app.app.kill_download_tree", Mock())
    command = ds.build_download_command(task, yt_dlp_path="yt-dlp", bin_path="")
    restored = tmp_path / "archive.webm"
    restored.write_bytes(b"only copy of a different recording")
    service._run_media_process(task, command)
    assert task.status == "paused"
    if replace != "stopping":
        assert source.read_bytes() == b"download"

    if replace == "paused":
        restored.replace(source)
    App.cancel_download(app, task)
    assert task.status == "cancelled"
    if replace:
        assert source.read_bytes() == b"only copy of a different recording"
    else:
        assert not source.exists()
