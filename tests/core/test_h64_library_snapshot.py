"""Commit from an independent connection while Statistics reads History."""
import sqlite3
from contextlib import closing

from core.history import HistoryDB


def test_statistics_cannot_count_minutes_before_counting_the_finished_job(tmp_path):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db, closing(sqlite3.connect(path)) as writer:
        row = db.insert_transcription("meeting.wav")
        committed = []

        def other_desktop(sql):
            if "SUM(duration_seconds)" in sql and not committed:
                with writer:
                    writer.execute(
                        "UPDATE transcriptions SET status='finished', language='en', "
                        "duration_seconds=120 WHERE id=?", (row,),
                    )
                committed.append(row)

        db._conn.set_trace_callback(other_desktop)
        try:
            values = db.stats()
        finally:
            db._conn.set_trace_callback(None)

        assert committed == [row]
        assert not db._conn.in_transaction
        assert db.stats()["transcriptions_finished"] == 1
        assert (values["transcriptions_finished"], values["transcription_minutes"],
                values["top_languages"]) in [(0, 0.0, []), (1, 2.0, [("en", 1)])]
