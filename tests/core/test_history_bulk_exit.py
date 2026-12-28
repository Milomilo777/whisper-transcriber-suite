import sqlite3

from core.history import HistoryDB


def test_bulk_exit_and_decline(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        ids = db.record_waiting_batch((f"{i}.wav", "en", "transcribe", {}) for i in range(80))
        db._conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 12)
        assert db.mark_transcriptions_closed_by_user(ids[:-1] * 2) == 79
        assert db.dismiss_interrupted_transcriptions(ids[:-2] * 2) == 78
        assert [r["id"] for r in db.list_interrupted_transcriptions()] == [ids[-2]]
        assert db.mark_transcriptions_closed_by_user(ids) == 1
