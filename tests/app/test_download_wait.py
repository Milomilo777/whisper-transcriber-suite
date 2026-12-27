from queue import Queue
from unittest.mock import Mock

from app.app import App
from app.services import download_service as ds
from tests.core.test_thread_marshalling_and_selection import _download_task, _fake_download_refresh_app


def test_only_download_sleep():
    prefix = "[download] Sleeping "
    for bad in ("0", "-1", "1e2", "NaN", "3600.1", "۲", "1.2.3", "9" * 400):
        assert ds._sleep_seconds(prefix + bad + " seconds") == 0
    line = prefix + "2.2 seconds as required by the site..."
    for bad in ("درس‌اول " + line, "https://example.org/" + line, prefix + "2 secondsx"):
        assert ds._sleep_seconds(bad) == 0
    assert ds._sleep_seconds(line) == 2.2
    assert ds._sleep_seconds(prefix + "3600 seconds") == 3600


def test_wait_rows(monkeypatch):
    tasks = [_download_task("درس‌中文") for i in range(100)]
    app = _fake_download_refresh_app(tasks)
    app.download_events = Queue()
    service = app.download_service = ds.DownloadService(app)
    service.save_queue = Mock()
    app.refresh_download_queue = lambda: App.refresh_download_queue(app)
    app.download_tree.item = Mock()
    app.after = Mock()
    monkeypatch.setattr(ds.time, "monotonic", lambda: now)
    now = 10
    for t in tasks:
        t.status, t.progress, t._run_generation = "running", 42, 1
        for _ in range(2):
            app.download_events.put(ds._RunEvent("download_wait", t, 12.2, 1))
    service._poll_once()
    assert len(service._waits) == 100
    assert service.wait_seconds(t) == 3
    tasks[0].status = "paused"
    tasks[1]._run_generation += 1
    tasks[2].status = "error"
    tasks.pop(3)
    app.refresh_download_queue()
    app.download_events.put(ds._RunEvent("progress", tasks[3], 53, 1))
    app.download_events.put(ds._RunEvent("progress", t, 0, 0))
    for now, seconds in ((11, 2), (12, 1), (13, 0)):
        service._poll_once()
        assert len(service._waits) == (95 if seconds else 0)
        assert service.wait_seconds(t) == seconds and t.progress == 42
        status = app.download_tree.item.call_args.kwargs["values"][3]
        assert (f"Waiting {seconds} s" in status) if seconds else "Waiting" not in status
    app.after.assert_not_called()


def test_reader_drains_wait(monkeypatch, tmp_path):
    t = _download_task("درس‌اول")
    t.folder, t.status, t._run_generation = str(tmp_path), "running", 7
    app = _fake_download_refresh_app([t])
    app.download_events, app.entry_file = Queue(), __file__
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "_plan_pass", lambda *args: [])
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(ds.time, "monotonic", lambda: 10)
    monkeypatch.setattr(ds.time, "sleep", Mock(side_effect=AssertionError))
    proc = Mock()
    proc.stdout = iter(["[download] Sleeping 1.20 seconds ...", "[download]  53.0% of 1MiB", "ERROR: 中文"])
    proc.wait.return_value = proc.returncode = 1
    monkeypatch.setattr(ds.subprocess, "Popen", Mock(return_value=proc))
    service._transfer_media(None, t, ["yt-dlp", "--", t.url], 7)
    events = [e for e in app.download_events.queue if e[0] in ("download_wait", "progress")]
    assert [(e[0], e[2], e.generation) for e in events] == [
        ("download_wait", 11.2, 7), ("download_wait", 0, 7), ("progress", 53, 7)]
