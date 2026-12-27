"""Batch choices, history and queue backoff without a desktop."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as downloads
from app.services.playlist_service import downloaded, initial_selection, select_visible
from core.history import HistoryDB
from core.playlist import Entry


def videos(n):
    return [Entry("youtube", str(i), f"https://www.youtube.com/watch?v={i}", "فیلم‌中文") for i in range(n)]


def test_selection_limits():
    assert initial_selection(videos(100), {("youtube", "0")}) == set(range(1, 100))
    assert not initial_selection(videos(101), set())
    selected = {250}
    select_visible(selected, range(250))
    assert selected == set(range(199)) | {250}


def test_bulk_downloads(tmp_path):
    media = tmp_path / "مستند‌集.mp3"
    sub = tmp_path / "مستند‌集.txt"
    sub.write_text("ไทย", encoding="utf8")
    with HistoryDB(tmp_path / "history.db") as db:
        for link in ("https://youtu.be/1?t=60", "https://example.org/watch?v=2", "https://youtube.com/watch?v=3"):
            row = db.insert_download(url=link, title="تعلیم", folder=str(tmp_path), format_label="Audio")
            db.finish_download(row, "finished", [str(media if "v=3" not in link else tmp_path / "gone")])
        # Legacy records in this batch share one second. A later completion
        # at the same location takes over the path, even for an unknown link.
        db._conn.execute("UPDATE downloads SET finished_at=(SELECT MAX(started_at) FROM downloads)")
        tr = db.insert_transcription(str(media))
        db.finish_transcription(tr, "finished", [str(sub)])
        queries = []
        db._conn.set_trace_callback(queries.append)
        assert downloaded(db, videos(5)) == {("youtube", "1")}
        assert len(queries) == 1
        sub.unlink()
        assert downloaded(db, videos(5)) == set()
        media.write_bytes(b"media")
        assert downloaded(db, videos(5)) == {("youtube", "1")}


def queue(monkeypatch):
    app = SimpleNamespace(download_queue=[], download_current=None, refresh_download_queue=Mock(),
                          log=Mock(), ensure_online=Mock(return_value=True))
    service = downloads.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", Mock())
    monkeypatch.setattr(downloads, "_report_download_failure", Mock())
    return app, service


def add(service, n=6, **extra):
    return service.enqueue_entries(videos(n), mode="Audio", output="mp3", folder=".", rate=64,
                                   auto_transcribe=True, language="fa", translate=False, **extra)


def test_options_no_form(monkeypatch):
    app, service = queue(monkeypatch)
    assert add(service, 200)
    assert not add(service, 201)
    assert len(app.download_queue) == 200
    first = app.download_queue[0]
    assert first.auto_transcribe and first.transcribe_language == "fa" and first.download_rate_limit_kib == 64
    assert first.format_info["audio"]["kind"] == "best_audio" and first.format_info["video"] is None
    assert "--no-playlist" in downloads.build_download_command(first, yt_dlp_path="yt-dlp", bin_path="")
    service.process_queue.assert_called_once()
    app.refresh_download_queue.assert_called_once()


def test_policy_first(monkeypatch):
    app, service = queue(monkeypatch)
    monkeypatch.setattr(service, "_refused_store_policy", Mock(return_value=True))
    assert not add(service)
    app.ensure_online.assert_not_called()
    service._refused_store_policy.return_value = False
    app.ensure_online.return_value = False
    assert not add(service)
    assert not app.download_queue


@pytest.mark.parametrize("error", ["HTTP Error 429", "Sign in to confirm", "Network is unreachable"])
def test_hold_once_and_resume(monkeypatch, error):
    app, service = queue(monkeypatch)
    add(service)
    rows = app.download_queue
    for task in rows[:3]:
        assert rows[-1].status == "waiting"
        app.download_current = task
        service._dispatch_event(app, "error", task, error)
    assert all(t.status == "paused" and t.paused for t in rows[3:])
    assert app.log.call_count == 4
    app.download_service = service
    App.resume_download(app, rows[3])
    assert all(t.status == "waiting" and not t.paused for t in rows[3:])


def test_mixed_errors_do_not_hold_or_skip_delay(monkeypatch):
    app, service = queue(monkeypatch)
    add(service)
    for task, error in zip(app.download_queue, ["HTTP Error 429", "HTTP Error 429", "Sign in", "private video", "Sign in"]):
        app.download_current = task
        service._dispatch_event(app, "error", task, error)
    assert app.download_queue[-1].status == "waiting"
    launch = Mock()
    monkeypatch.setattr("core._threads.safe_thread", launch)
    downloads.DownloadService.process_queue(service)
    launch.assert_not_called()
    monkeypatch.setattr(downloads.time, "monotonic", lambda: 1e12)
    downloads.DownloadService.process_queue(service)
    downloads.DownloadService.process_queue(service)
    launch.assert_called_once()


def test_waiting_exit(monkeypatch):
    from tests.app.test_exit_and_main_loop import _exit_self
    app = _exit_self([], monkeypatch)
    app.download_queue = [SimpleNamespace(status=s) for s in ["running", "waiting", "waiting"]]
    ask = Mock(return_value=False)
    monkeypatch.setattr("app.app.messagebox.askyesno", ask)
    App.on_exit(app)
    assert "2" in ask.call_args.args[1] and "waiting" in ask.call_args.args[1]


def test_offline_after_addition_holds_instead_of_failing_every_row(monkeypatch):
    app, service = queue(monkeypatch)
    add(service)
    monkeypatch.setattr(downloads.offline, "is_offline", lambda: True)
    launch = Mock()
    monkeypatch.setattr("core._threads.safe_thread", launch)
    for _ in range(3):
        downloads.DownloadService.process_queue(service)
    launch.assert_not_called()
    assert app.log.call_count == 1
    assert all(t.status == "paused" for t in app.download_queue)


@pytest.mark.parametrize("case", ["speech", "captions", "format", "language", "same"])
def test_retry_preserves_caption_choice(monkeypatch, case):
    app, service = queue(monkeypatch)
    app.download_service = service
    assert add(service, 1, captions_first=case != "speech")
    failed, = app.download_queue
    failed.status = "error"
    assert add(service, 1, captions_first=case != "captions",
               caption_formats=("txt",) if case == "format" else ("srt",))
    active = app.download_queue[-1]
    if case == "language":
        active.transcribe_language = "zh"
    App._rerun_download(app, failed)
    if case == "same":
        assert app.download_queue == [failed, active]
    else:
        _, _, retry = app.download_queue
        assert retry.captions_first == failed.captions_first
        assert retry.media_source is None


def test_retry_keeps_video_identity(monkeypatch):
    app, service = queue(monkeypatch)
    add(service, 1)
    app.download_service = service
    monkeypatch.setattr(service, "offer_saved", lambda t: False)
    App._rerun_download(app, app.download_queue[0])
    retry = app.download_queue[-1]
    assert retry.from_playlist and retry.video_key == ("youtube", "0")


def test_persisted_keys_match_different_urls_only_on_same_site(tmp_path, monkeypatch):
    app, service = queue(monkeypatch)
    add(service, 1)
    task = app.download_queue[0]
    path = tmp_path / "ไฟล์.mp3"
    path.write_bytes(b"audio")
    with HistoryDB(tmp_path / "saved.db") as db:
        app.history = db
        service._start_history(task)
        assert service._finish_history(task, "finished", [str(path)])
    with HistoryDB(tmp_path / "saved.db") as db:
        assert downloaded(db, [Entry("other", "0", task.url, "test")]) == set()
        assert downloaded(db, [Entry("youtube", "0", "https://example.org/alternate", "new")]) == {("youtube", "0")}


@pytest.mark.parametrize("title", ["فیلم‌نامه", "錄影", "ไทย", "Tiếng Việt", "العربية", "Video"])
def test_same_long_title_uses_a_free_windows_name(tmp_path, title):
    from core.download_guard import PlannedItem, choose_number, numbered
    budget = downloads.title_byte_budget(str(tmp_path), windows=True)
    stem = downloads.trim_title(title * 500, budget)
    target = tmp_path / (stem + ".mp3")
    target.write_bytes(b"first")
    item = PlannedItem(str(tmp_path / (stem + ".webm")), str(target))
    assert choose_number([item], set(), set()) == 1
    assert str(tmp_path / (stem + " (1).mp3")) == numbered(item, 1).final
    assert target.read_bytes() == b"first"
