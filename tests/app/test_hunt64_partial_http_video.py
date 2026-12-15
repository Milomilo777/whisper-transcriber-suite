"""An unsolicited range can be shorter than the file and match Content-Length."""
from io import BytesIO
from queue import Queue
from types import SimpleNamespace

from app.services import download_service as ds
from tests.core.test_smtv_target_collision import VIDEO, _task


class _PartialVideo(BytesIO):
    status = 206
    headers = {"Content-Length": "4", "Content-Range": "bytes 0-3/100",
               "Content-Type": "video/mp4"}

    def getcode(self):
        return self.status


def test_direct_site_does_not_publish_a_prefix_as_the_video(tmp_path, monkeypatch):
    events = Queue()
    service = ds.DownloadService(SimpleNamespace(download_events=events))
    monkeypatch.setattr(ds.urllib.request, "urlopen", lambda *a, **kw: _PartialVideo(b"ftyp"))
    task = _task(tmp_path)
    service._run_smtv_with_fallback(task, 1, object())
    terminal = [event[0] for event in events.queue if event[0] in ("error", "done_full")]

    assert terminal == ["error"]
    assert not (tmp_path / VIDEO).exists()
