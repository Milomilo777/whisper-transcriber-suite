"""A playlist can contain a finished single-stream item named Talk.temp."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import download_service as ds
from core.download_guard import PlannedItem
from tests.core.test_downloads_keep_user_files import _task


def test_cancel_second_download_keeps_first_temp_title(tmp_path, monkeypatch):
    app = SimpleNamespace(download_events=Queue(), entry_file=__file__, app_config={})
    service = ds.DownloadService(app)
    task = _task(tmp_path, mode="Audio and video", output="mp4")
    task.status = "running"
    first, second = tmp_path / "Talk.temp.mp4", tmp_path / "Part two.mp4"
    part = tmp_path / "Part two.mp4.part"
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    plan = [PlannedItem(str(p), str(p)) for p in (first, second)]
    monkeypatch.setattr(service, "_plan_pass", lambda *args: plan)
    monkeypatch.setattr(ds, "yt_dlp_js_args", lambda path: [])
    app.yt_dlp_path = lambda: "yt-dlp"
    app.bin_path = lambda: ""

    def lines():
        yield f"[download] Destination: {first}"
        first.write_bytes(b"complete video")
        yield "[download] 100% of 1.00MiB"
        yield f"[download] Destination: {second}"
        part.write_bytes(b"unfinished")
        task.cancelled = True

    proc = Mock(stdout=lines())
    proc.wait.return_value = 1
    monkeypatch.setattr(ds.subprocess, "Popen", lambda *a, **kw: proc)
    service._media_phase(task)
    assert not part.exists()
    assert first.read_bytes() == b"complete video"
