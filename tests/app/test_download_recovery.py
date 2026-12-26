"""Recovery owns only unfinished, explicitly offered download rows."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from core.history import HistoryDB
from core.playlist import Entry


def window(db):
    app = SimpleNamespace(history=db, download_queue=[], download_current=None,
                          ensure_online=Mock(return_value=True), log=Mock())
    service = app.download_service = DownloadService(app)
    service.process_queue = Mock()
    app.refresh_download_queue = service.save_queue
    return app


def seed(app, n=6):
    service = app.download_service
    assert service.enqueue_entries(
        [Entry("youtube", str(i), f"https://youtube.com/watch?v={i}", "خانه‌ام ไทย") for i in range(n)],
        mode="Audio", output="mp3", folder="D:/中文/کلاس‌ها", rate=64,
        auto_transcribe=True, language="fa", translate=True, captions_first=True,
        caption_formats=("srt", "txt"),
    )


def test_recover_batch(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        app = window(db)
        seed(app, 200)
        svc = app.download_service
        first, second, third, fourth, *_ = app.download_queue
        svc._start_history(first)
        db.finish_download(first.history_id, "finished")
        second.status = "running"
        svc._start_history(second)
        third.status = "paused"
        third.paused = True
        fourth.status = "cancelled"
        svc._hold_playlist("rate")
        svc.save_queue()
    with HistoryDB(path) as db:
        db.mark_interrupted_on_launch()
        app = window(db)
        ask = Mock(return_value=True)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        assert not app.download_queue
        App._maybe_offer_crash_resume(app)
        ask.assert_called_once()
        rows = app.download_queue
        assert len(rows) == 198
        assert rows[0].video_key == ("youtube", "1")
        assert rows[0].status == "waiting" and rows[1].status == "paused"
        assert rows[1].playlist_hold is None
        assert rows[2].playlist_hold is rows[-1].playlist_hold is not None
        assert rows[-1].captions_first and rows[-1].format_info["caption_formats"] == ("srt", "txt")
        assert rows[-1].auto_transcribe and rows[-1].translate_to_english
        assert rows[-1].transcribe_language == "fa" and rows[-1].folder == second.folder
        App.resume_download(app, rows[2])
        assert rows[-1].status == "waiting" and rows[1].paused
        assert len(db.list_downloads(500)) == 200


@pytest.mark.parametrize("block", ["offline", "store", "decline", "cleared"])
def test_offer_policy(tmp_path, monkeypatch, block):
    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db))
        db.mark_interrupted_on_launch()
        app = window(db)
        app.ensure_online.return_value = block != "offline"
        if block == "store":
            from core import distribution
            monkeypatch.setattr(distribution, "require_link_download",
                                Mock(side_effect=distribution.StoreFeatureUnavailable("Unavailable")))

        def ask(*args, **kwargs):
            if block == "cleared":
                with db._txn() as conn:
                    conn.execute("DELETE FROM downloads")
            return block != "decline"

        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App._maybe_offer_crash_resume(app)
        assert not app.download_queue
        if block == "store":
            app.log.assert_called_once()
        assert bool(db.interrupted_downloads()) == (block in ("offline", "store"))


def test_private_links_and_metadata(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        app = window(db)
        for url in ("https://example.org/movie", "https://user:dummy@example.org/1",
                    "https://example.org/2?cookie=dummy", "https://example.org/3?password=dummy"):
            app.download_queue.append(VideoDownloadTask(
                url, ".", "Audio", {"mode": "Audio", "output": "mp3",
                "audio": {"kind": "best_audio", "cookies": "dummy"}, "browser": "dummy"}, url))
        app.refresh_download_queue()
        for task in app.download_queue:
            app.download_service._start_history(task)
        assert "dummy" not in str(db.list_downloads())
        assert len([r for r in db.list_downloads() if r["queue_options"]]) == 1


def test_one_offer_and_late_finish(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db), 2)
        media = tmp_path / "عربي‌Việt.mp3"
        media.write_bytes(b"audio")
        db.insert_transcription(str(media))
        db.mark_interrupted_on_launch()
        app = window(db)
        app.queue = []
        app._when_worker_ready = Mock()
        prompts = []

        def answer(title, prompt, **kwargs):
            prompts.append(prompt)
            db.finish_download(1, "finished")
            return True

        monkeypatch.setattr("app.app.messagebox.askyesno", answer)
        App._maybe_offer_crash_resume(app)
        assert len(prompts) == 1 and "transcription" in prompts[0] and "download" in prompts[0]
        assert [t.history_id for t in app.download_queue] == [2]
        app._when_worker_ready.assert_called_once()


def test_queue_survives_bad_neighbour(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        app = window(db)
        bad = VideoDownloadTask("https://example.org/a", ".", "Audio", {"mode": "Audio"})
        bad.section_start = float("nan")
        app.download_queue.append(bad)
        seed(app, 2)
        db.mark_interrupted_on_launch()
        assert len(db.interrupted_downloads()) == 2
