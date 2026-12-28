"""Pause during extraction, then restore a different recording before Cancel."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as ds
from core.download_guard import PlannedItem
from tests.core.test_downloads_keep_user_files import _task


@pytest.mark.parametrize("converted", [False, True])
def test_short_input_is_reported(tmp_path, monkeypatch, converted):
    source = tmp_path / "Talk.wav"
    task = _task(tmp_path, output="wav")
    service = ds.DownloadService(SimpleNamespace(download_events=Queue(), entry_file=__file__, app_config={}))
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    monkeypatch.setattr(service, "_plan_pass", lambda *args: [PlannedItem(str(source), str(source))])

    def lines():
        yield f"[download] Destination: {source}"
        original = source.with_suffix(".orig.wav") if converted else source
        original.write_bytes(b"RIFF" + bytes(4) + b"WAVEdata" + (32).to_bytes(4, "little") + b"x")
        if converted:
            source.write_bytes(b"converted")
        yield f"[ExtractAudio] Destination: {source}"

    proc = Mock(stdout=lines())
    proc.wait.return_value = 0
    monkeypatch.setattr(ds.subprocess, "Popen", lambda *a, **kw: proc)
    monkeypatch.setattr(ds, "kill_download_tree", Mock())
    command = ds.build_download_command(task, yt_dlp_path="yt-dlp", bin_path="")
    code, error, _, saved, _ = service._run_media_process(task, command)
    assert not code and not error and saved
    assert task.missing_parts == 1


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


def test_rerun_transfers_the_source_identity_and_merge_evidence(tmp_path, monkeypatch):
    task = _task(tmp_path)
    task.status = "error"
    app = SimpleNamespace(download_queue=[task], refresh_download_queue=Mock(),
                          download_service=Mock(offer_saved=Mock(return_value=False)), download_events=Queue())
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    source = tmp_path / "Talk.webm"
    source.write_bytes(b"download")
    task.pending_sources = [str(source)]
    task.created_paths = [str(source)]
    task.source_snapshots = {str(source): source.stat()}
    task.merge_temps = {"Talk.temp.mp4"}
    task.stream_format_ids = {"137", "140"}
    task._start_listing = frozenset({"other.mp4"})

    App._rerun_download(app, task)
    retry = app.download_queue[-1]
    assert retry.source_snapshots == {str(source): source.stat()}
    assert retry.merge_temps == {"Talk.temp.mp4"}
    assert retry.stream_format_ids == {"137", "140"}
    assert retry._start_listing == task._start_listing
    assert not task.source_snapshots and not task.merge_temps and not task.stream_format_ids
    service = ds.DownloadService(app)
    assert service.remove_partial_files(task) == []
    assert service.remove_partial_files(retry) == [str(source)]
