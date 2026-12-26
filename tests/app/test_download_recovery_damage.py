"""Damaged History cells must not hide healthy downloads or prompt forever."""
import json

import pytest

from app.services.download_service import _job_key, _recover_download
from core.history import HistoryDB
from tests.app.test_download_recovery import seed, window


@pytest.mark.parametrize("explicit", [True, False])
def test_old_audio_playlist_claim(tmp_path, explicit):
    with HistoryDB(tmp_path / "history.db") as db:
        app = window(db)
        seed(app, 1)
        db.mark_interrupted()
        row, = db.interrupted_downloads()
        options = json.loads(row["queue_options"])
        if explicit:
            options["format_info"]["video"] = None
        else:
            options["format_info"].pop("video", None)
        row["queue_options"] = json.dumps(options)
        assert _job_key(_recover_download(row, {})) == _job_key(app.download_queue[0])
        options["fields"]["from_playlist"] = False
        row["queue_options"] = json.dumps(options)
        assert ("video" in _recover_download(row, {}).format_info) == explicit


def test_bad_sources_do_not_block_the_queue(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db), 200)
        db.mark_interrupted()
        rows = db.interrupted_downloads()
        with db._txn() as conn:
            for row, source in zip(rows, [[], {}, True, -2, 2.5, "1", 2**100, 1]):
                options = json.loads(row["queue_options"])
                options["source"] = source
                conn.execute("UPDATE downloads SET queue_options=? WHERE id=?",
                             (json.dumps(options), row["id"]))
        rows = db.interrupted_downloads()
        assert [_recover_download(r, {}).recovery_source_id for r in rows[:8]] == [0] * 7 + [1]
        app = window(db)
        app.download_service.restore_queue(rows, True)
        assert [t.history_id for t in app.download_queue] == list(range(1, 201))


def test_bad_cells_and_temporary_refusal(tmp_path):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        seed(window(db), 9)
        db.mark_interrupted()
        with db._txn() as conn:
            conn.execute("UPDATE downloads SET queue_options='{' WHERE id=2")
            for i, name in enumerate(("queue_options", "title", "folder", "format_label", "url"), 3):
                conn.execute(f"UPDATE downloads SET {name}=CAST(x'FF' AS TEXT) WHERE id=?", (i,))
            conn.execute("UPDATE downloads SET status='paused' WHERE id=8")
        assert len(db.interrupted_downloads()) == 9
        app = window(db)
        rows = app.download_service.recovery_candidates()
        assert [r["id"] for r in rows] == [1, 8, 9]
        app.log.assert_called_once()
        app.ensure_online.return_value = False
        app.download_service.restore_queue(rows, True)
        assert not app.download_queue
    with HistoryDB(path) as db:
        app = window(db)
        rows = app.download_service.recovery_candidates()
        assert [r["id"] for r in rows] == [1, 8, 9]
        app.log.assert_not_called()
        assert {r["id"] for r in db.list_downloads() if r["status"] == "error" and r["error"]} == set(range(2, 8))
        app.download_service.restore_queue(rows, True)
        assert [(t.history_id, t.paused) for t in app.download_queue] == [(1, False), (8, True), (9, False)]


def test_only_damaged_rows_do_not_reappear(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db), 11)
        db.mark_interrupted()
        rows = db.interrupted_downloads()
        with db._txn() as conn:
            for row, (field, bad) in zip(rows, [
                ("video_key", [{}, "123"]), ("format_info", {"caption_formats": ["srt", []]}),
                ("audio_language", {}), ("section_end", float("inf")),
                ("caption_langs", {"fa": []}), ("transcribe_language", []),
                ("auto_transcribe", "false"), ("format_info", {"audio": {"kind": []}}),
                ("format_info", {"output": []}), ("hold", 1), ("format_info", {"audio": {"kind": "smtv"}}),
            ]):
                options = json.loads(row["queue_options"])
                target = options if field in options else options["fields"]
                target[field] = bad
                conn.execute("UPDATE downloads SET status='paused', queue_options=? WHERE id=?",
                             (json.dumps(options), row["id"]))
        app = window(db)
        assert not app.download_service.recovery_candidates()
        assert not app.download_service.recovery_candidates()
        app.log.assert_called_once()
        assert not db.interrupted_downloads()


def test_late_repair_or_finish_wins(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db), 3)
        db.mark_interrupted()
        with db._txn() as conn:
            conn.execute("UPDATE downloads SET queue_options='{' WHERE id=1")
            conn.execute("UPDATE downloads SET folder=NULL WHERE id=2")
        stale = db.interrupted_downloads()
        db.finish_download(1, "finished")
        with db._txn() as conn:
            conn.execute("UPDATE downloads SET folder='فارسی‌عربي中文ไทยViệt' WHERE id=2")
        app = window(db)
        monkeypatch.setattr(db, "interrupted_downloads", lambda: stale)
        assert [r["id"] for r in app.download_service.recovery_candidates()] == [3]
        assert {r["id"]: r["status"] for r in db.list_downloads()} == {
            1: "finished", 2: "interrupted", 3: "interrupted",
        }
        app.log.assert_not_called()
