"""Legacy migration has to leave History ready for the next new job."""
import sqlite3
from contextlib import closing

from core.history import HistoryDB, import_legacy_history


def test_largest_legacy_id_does_not_prevent_recording_new_jobs(tmp_path):
    source, destination = tmp_path / "old.db", tmp_path / "new.db"
    with HistoryDB(source) as db:
        db.insert_transcription("legacy.wav")
    with HistoryDB(destination) as db:
        db.insert_transcription("current.wav")
    with closing(sqlite3.connect(source)) as conn, conn:
        conn.execute(
            "INSERT INTO transcriptions(id,file_path,status) VALUES(?,?,'finished')",
            ((1 << 63) - 1, "last.wav"),
        )
        conn.execute(
            "INSERT INTO downloads(id,url,status) VALUES(?,?,'finished')",
            ((1 << 63) - 1, "legacy",),
        )
    import_legacy_history(source, destination, "legacy-source")

    with HistoryDB(destination) as db:
        assert db.insert_transcription("next.wav") > 0
        assert db.insert_download("next") > 0
        assert db.insert_download("another") > 0
        assert {row["url"] for row in db.list_downloads()} == {"legacy", "next", "another"}
        assert {row["file_path"] for row in db.list_transcriptions()} == {
            "legacy.wav", "current.wav", "last.wav", "next.wav",
        }
