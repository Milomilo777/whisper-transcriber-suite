"""Download reuse and outstanding speech requests share the transfer row."""
import sqlite3
from contextlib import closing

import pytest

from core.history import HistoryDB


def test_old_downloads_survive_migration_without_claiming_proof(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
            CREATE TABLE downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, title TEXT,
                folder TEXT, format_label TEXT, status TEXT NOT NULL, started_at INTEGER,
                finished_at INTEGER, output_paths TEXT, detected_language TEXT, error TEXT
            );
            INSERT INTO downloads(url,status,output_paths)
            VALUES ('video','finished','["old.mp4"]');
        """)
    # Other app instances can temporarily defer the migration on opening.
    def locked(_self):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(HistoryDB, "_create_schema", locked)
        with HistoryDB(path) as db:
            assert db.list_downloads()[0]["output_paths"] == ["old.mp4"]
    for _ in range(2):
        with HistoryDB(path) as db:
            row, = db.matching_downloads("video")
            assert row["output_paths"] == ["old.mp4"]
            assert row["media_info"] is None
            assert db.pending_downloads() == []
    with HistoryDB(path) as db:
        info = {"legacy": True, "stamp": [3, 5, 8, 13]}
        assert db.set_transcript_pending(row["id"], True, media_info=info)
    with HistoryDB(path) as db:
        assert db.pending_downloads()[0]["media_info"] == info


@pytest.mark.parametrize("name", ["گفت‌وگو", "گفتوگو", "演讲"])
def test_pending_survives_restart_and_leaves_no_orphan_after_clear(tmp_path, name):
    path = tmp_path / "history.db"
    output = str(tmp_path / f"{name}.mp4")
    info = {"stamp": [2**76, 125, 456, 789], "language": "fa"}
    with HistoryDB(path) as db:
        row_id = db.insert_download(name)
        assert db.finish_download(row_id, "finished", [output], media_info=info, transcript_pending=True)
        db.insert_download(name)
        db.finish_download(db.insert_download(name), "error", [output])
        db.finish_download(db.insert_download(name + "x"), "finished", [output])

    with HistoryDB(path) as db:
        row, = db.pending_downloads()
        assert row["media_info"] == info and row["output_paths"] == [output]
        assert db.matching_downloads(name) == [row]
        assert db.set_transcript_pending(row_id, False)
        assert db.pending_downloads() == []
        assert db.matching_downloads(name)[0]["media_info"] == info
        assert db.set_transcript_pending(row_id, True)
        with db._txn() as conn:
            conn.execute("DELETE FROM downloads")
        assert not db.set_transcript_pending(row_id, True)
        assert not db.matching_downloads(name) and not db.pending_downloads()


def test_corrupt_evidence_is_never_offered_as_legacy(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        row_id = db.insert_download("url")
        db.finish_download(row_id, "finished", ["new.mp4"], media_info={}, transcript_pending=True)
        for raw in ("null", "[]", "{"):
            with db._txn() as conn:
                conn.execute("UPDATE downloads SET media_info=?", (raw,))
            assert db.matching_downloads("url")[0]["media_info"] == {}
        assert db.reopen_download(row_id)
        assert not db.pending_downloads()
        assert not db.set_transcript_pending(row_id, True)
        assert not db.matching_downloads("url")


def test_lookups_reach_beyond_recent_list_and_keep_exact_urls(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        url = "https://example.invalid/Clip?item=42"
        first = db.insert_download(url)
        db.finish_download(first, "finished", ["first.mp4"], transcript_pending=True)
        second = db.insert_download(url)
        db.finish_download(second, "finished", ["second.mp4"])
        with db._txn() as conn:
            conn.executemany(
                "INSERT INTO downloads(url,status) VALUES (?,'finished')",
                [(url.lower(),)] * 201,
            )
        assert all(row["url"] != url for row in db.list_downloads())
        assert [r["id"] for r in db.matching_downloads(url)] == [second, first]
        assert [r["id"] for r in db.pending_downloads()] == [first]
