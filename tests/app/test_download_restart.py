"""Transfer identity and user decisions must survive a restart."""
import sqlite3
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from core.history import HistoryDB
from tests.app.test_download_recovery import window, seed
from tests.app.test_exit_and_main_loop import _exit_self


def request(folder, language=None):
    task = VideoDownloadTask("https://example.org/1", str(folder), "Audio -> mp3",
                             {"mode": "Audio", "output": "mp3", "audio": {"kind": "best_audio"}},
                             "خانه‌ام عربي ไทย 中文 Việt")
    task.auto_transcribe = bool(language)
    task.transcribe_language = language
    return task


def add(app, task):
    app.download_queue.append(task)
    app.refresh_download_queue()


def restore(path):
    with HistoryDB(path) as db:
        db.mark_interrupted_on_launch()
        app = window(db)
        app.download_service.restore_queue(db.interrupted_downloads(), True)
        return app.download_queue


@pytest.mark.parametrize("mode", ["playlist", "minimal", "audio", "video", "changed", "form"])
def test_claim_after_restart(tmp_path, monkeypatch, mode):
    path = tmp_path / "history.db"
    monkeypatch.setattr(ds, "_claims_path", lambda: tmp_path / "claims.json")
    final = str(tmp_path / "می‌روم.mp3")
    command = ["tool", "-o", str(tmp_path / "%(title)s.%(ext)s")]
    plan = [ds.download_guard.PlannedItem(final, final)]
    part = tmp_path / "می‌روم.mp3.part"
    with HistoryDB(path) as db:
        app = window(db)
        if mode == "playlist":
            app.refresh_download_queue = Mock()
            seed(app, 1)
            task = app.download_queue[0]
            task.folder = str(tmp_path)
            app.download_service.save_queue()
        else:
            task = request(tmp_path)
            if mode in ("audio", "changed"):
                task.format_info["video"] = None
            elif mode == "form":
                task.format_info["video"] = {"kind": "format_id", "format_id": "18", "has_audio": True}
            elif mode == "video":
                task.format_info.update(mode="Audio and video", video={"kind": "best_video"}, output="mp4")
            add(app, task)
        try:
            app.download_service._claim_names(task, command, plan, [])
            part.write_bytes(b"content" * 300)
            ds._note_claim_files(task, [str(part)])
        finally:
            ds._release_run_claims(task)
    monkeypatch.setattr(ds, "_SESSION", "next")
    row, = restore(path)
    assert ds._job_key(row) == ds._job_key(task)
    if mode == "changed":
        part.write_bytes(b"other")
    try:
        reopened = window(None)
        reopened.download_events = Mock()
        _, _, stamps, number = reopened.download_service._claim_names(row, command, plan, [])
        assert bool(stamps) == (mode != "changed")
        assert number == int(mode == "changed")
    finally:
        ds._release_run_claims(row)


@pytest.mark.parametrize("running", [False, True])
def test_persist_merged_request(tmp_path, running):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        app = window(db)
        task = request(tmp_path)
        add(app, task)
        if running:
            task.status = "running"
            app.download_service._start_history(task)
        other = request(tmp_path, "fa")
        other.translate_to_english = True
        assert app.download_service.offer_saved(other)
        assert db.list_downloads()[0]["status"] == task.status
    row, = restore(path)
    assert row.auto_transcribe and row.translate_to_english and row.transcribe_language == "fa"


@pytest.mark.parametrize("changed", [False, True])
def test_restore_language_dependency(tmp_path, changed):
    path = tmp_path / "history.db"
    media = tmp_path / "درس‌ها.mp3"
    with HistoryDB(path) as db:
        app = window(db)
        source = request(tmp_path, "fa")
        add(app, source)
        other = request(tmp_path, "en")
        assert not app.download_service.offer_saved(other)
        assert other.media_source is source
        add(app, other)
        media.write_bytes(b"audio" * 500)
        source.status, source.saved_path = "finished", str(media)
        assert app.download_service._finish_history(source, "finished", [str(media)])
    if changed:
        media.write_bytes(b"other")
    row, = restore(path)
    assert ds._source_media(row) == ("" if changed else str(media))


def test_caption_retry_does_not_reopen_active_speech(tmp_path):
    media = tmp_path / "درس‌ها.mp3"
    media.write_bytes(b"audio" * 500)
    with HistoryDB(tmp_path / "history.db") as db:
        app = window(db)
        source = request(tmp_path, "fa")
        add(app, source)
        source.status, source.saved_path = "transcribing", str(media)
        service = app.download_service
        assert service._finish_history(source, "finished", [str(media)])
        service._ask_saved = Mock(return_value="use")
        other = request(tmp_path, "zh")
        other.captions_first = True
        other.format_info.update(caption_formats=("srt",))
        assert not service.offer_saved(other)
        service._ask_saved.assert_not_called()
        assert source.transcribe_language == "fa"


@pytest.mark.parametrize("case", ["cleared", "locked", "retry", "ok"])
def test_pause_receipt(tmp_path, monkeypatch, case):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db, sqlite3.connect(path) as writer:
        app = window(db)
        task = request(tmp_path)
        add(app, task)
        task.status = "running"
        app.download_service._start_history(task)
        db._conn.execute("PRAGMA busy_timeout=15")
        if case == "cleared":
            with db._txn() as conn:
                conn.execute("DELETE FROM downloads")
        if case in ("locked", "retry"):
            writer.execute("BEGIN IMMEDIATE")
        task.status, task.paused = "paused", True
        app.refresh_download_queue()
        if case == "cleared":
            assert not task.saved_queue_state and not db.list_downloads()
        if case == "retry":
            writer.rollback()
        fake = _exit_self([], monkeypatch)
        vars(fake).update(vars(app))
        ask = Mock(return_value=False)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App.on_exit(fake)
        message = ask.call_args.args[1]
        writer.rollback()
        assert ("Could not keep 1 waiting or paused download" in message) == (case in ("locked", "cleared"))
        assert ("may start" in message) == (case == "locked")
        if case == "cleared":
            assert not db.list_downloads() and not task.saved_queue_state
        elif case != "locked":
            assert db.list_downloads()[0]["status"] == "paused"
    if case in ("ok", "retry"):
        row, = restore(path)
        assert row.paused and row.status == "paused"


@pytest.mark.parametrize("case", ["paused", "same", "different", "during"])
def test_offer_excludes_live_work(tmp_path, monkeypatch, case):
    with HistoryDB(tmp_path / "history.db") as db:
        if case != "paused":
            add(window(db), request(tmp_path, "fa"))
        db.mark_interrupted_on_launch()
        app = window(db)
        live = request(tmp_path, "en" if case == "different" else "fa")
        if case == "paused":
            live.status, live.paused = "paused", True
        if case != "during":
            add(app, live)

        def answer(*a, **k):
            if case == "during":
                add(app, live)
            return True

        ask = Mock(side_effect=answer)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App._maybe_offer_crash_resume(app)
        assert len(app.download_queue) == (2 if case == "different" else 1)
        if case == "paused":
            ask.assert_not_called()
            assert live.paused
        else:
            assert not db.interrupted_downloads()


def test_launch_snapshot_excludes_late_pause(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "history.db") as db:
        add(window(db), request(tmp_path))
        db.mark_interrupted_on_launch()
        app = window(db)
        app._launch_download_ids = db.recovery_download_ids()
        late = request(tmp_path, "en")
        late.paused, late.status = True, "paused"
        add(window(db), late)

        def answer(title, message, **kw):
            assert "1 unfinished" in message
            return True

        ask = Mock(side_effect=answer)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App._maybe_offer_crash_resume(app)
        ask.assert_called_once()
        assert [t.history_id for t in app.download_queue] == [1]
        assert [r["id"] for r in db.interrupted_downloads()] == [2]


def test_exit_rechecks_history_clear(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "history.db") as db:
        app = window(db)
        add(app, request(tmp_path))
        with db._txn() as conn:
            conn.execute("DELETE FROM downloads")
        fake = _exit_self([], monkeypatch)
        vars(fake).update(vars(app))
        ask = Mock(return_value=False)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App.on_exit(fake)
        assert "Could not keep 1 waiting or paused download" in ask.call_args.args[1]
        assert not db.list_downloads()


@pytest.mark.parametrize("during", ["answer", "online"])
def test_live_pause_claimed_while_asking(tmp_path, during):
    with HistoryDB(tmp_path / "history.db") as db:
        old = window(db)
        paused = request(tmp_path)
        paused.status, paused.paused = "paused", True
        add(old, paused)
        if during == "online":
            # Only runnable downloads need the online question.
            waiting = request(tmp_path)
            waiting.url += "2"
            add(old, waiting)
            db.mark_interrupted_on_launch()
        rows = db.interrupted_downloads()
        app = window(db)
        if during == "answer":
            app.download_queue.append(paused)
            app.download_service.restore_queue(rows, False)
        else:
            def accept(*args):
                app.download_queue.extend([paused, waiting])
                return True

            app.ensure_online.side_effect = accept
            app.download_service.restore_queue(rows, True)
            assert app.download_queue.pop() is waiting
        assert app.download_queue == [paused]
        assert db.interrupted_downloads() == rows


@pytest.mark.parametrize("damaged", [False, True])
def test_wrong_folder_dependency(tmp_path, damaged):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        app = window(db)
        first = request(tmp_path, "fa")
        add(app, first)
        other = request(tmp_path / "other", "en")
        other.media_source = first
        add(app, other)
        media = tmp_path / "語音.mp3"
        media.write_bytes(b"sound")
        assert app.download_service._finish_history(first, "finished", [str(media)])
        if damaged:
            with db._txn() as conn:
                conn.execute("UPDATE downloads SET folder=NULL WHERE id=?", (first.history_id,))
    row, = restore(path)
    assert row.media_source is None


@pytest.mark.parametrize("site", ["generic", "", "youtube", "vimeo", "same-url", "intranet"])
@pytest.mark.parametrize("stage", ["active", "language", "history", "restart"])
def test_url_alias_requires_known_video_identity(tmp_path, site, stage):
    from core.playlist import video_key

    path = tmp_path / "history.db"
    media = tmp_path / "درس‌ها 中文.mp3"
    media.write_bytes(b"audio" * 500)
    same = site in ("youtube", "vimeo", "same-url")
    with HistoryDB(path) as db:
        app = window(db)
        svc = app.download_service
        svc._ask_saved = Mock(return_value="cancel")
        source = request(tmp_path, "fa")
        other = request(tmp_path, "fa" if stage == "active" else "en")
        source.url = "https://school.example/1/lecture.mp4"
        other.url = source.url if site == "same-url" else "https://school.example/2/lecture.mp4"
        raw = {"id": "lecture", "extractor_key": "generic" if site == "same-url" else site}
        if site == "intranet":
            source.url = "https://vimeo/1/lecture.mp4"
            other.url = "https://vimeo/2/lecture.mp4"
            raw["extractor_key"] = "generic"
        source.video_key = video_key(raw, source.url)
        other.video_key = video_key(raw, other.url)
        assert source.video_key == other.video_key and source.video_key
        add(app, source)
        if stage in ("active", "language"):
            assert svc.offer_saved(other) == (same and stage == "active")
            assert other.media_source is (source if same and stage == "language" else None)
            return
        if stage == "restart":
            other.media_source = source  # may have been recorded by an earlier application
            add(app, other)
        source.status, source.saved_path = "finished", str(media)
        assert svc._finish_history(source, "finished", [str(media)])
        if stage == "history":
            assert svc.offer_saved(other) == same
            assert svc._ask_saved.call_count == int(same)
            return
    row, = restore(path)
    assert ds._source_media(row) == (str(media) if same else "")
