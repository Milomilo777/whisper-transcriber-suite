"""Search refresh after a round trip through an older writer."""
import json
import os
import sqlite3
from contextlib import closing

import pytest

from core import search


def test_legacy_index_write_invalidates_previous_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    source = tmp_path / "notes.json"
    path = str(source)
    public = '[{"text":"Guest"}]'
    source.write_text(public, encoding="utf-8")
    assert search.index_file(path) == 1

    # 2.3 through 2.5 replace the FTS rows and file stamp without a digest.
    source.write_text('[{"text":"Alice"}]', encoding="utf-8")
    stamp = source.stat()
    with closing(search._open_db()) as conn, conn:
        conn.execute("DELETE FROM segments_fts WHERE json_path=?", (path,))
        conn.execute("INSERT INTO segments_fts VALUES (?, 0, ?, ?, 0, 1)",
                     (path, "Alice", search.normalize_search_text("Alice")))
        conn.execute("INSERT OR REPLACE INTO indexed_files (json_path, mtime, size) VALUES (?, ?, ?)",
                     (path, stamp.st_mtime, stamp.st_size))
    assert search.search("Alice")

    # A redaction restores the original bytes but retains the older writer's stamp.
    source.write_text(public, encoding="utf-8")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert search.index_file(path) == 1
    assert not search.search("Alice")
    assert [hit.text for hit in search.search("Guest")] == ["Guest"]
    assert search.index_file(path) == 0


def test_first_guarded_refresh_is_atomic_and_keeps_other_search_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    first, other = tmp_path / "first.json", tmp_path / "other.json"
    for source, word in ((first, "Before"), (other, "Second")):
        source.write_text(json.dumps([{"text": word}]), encoding="utf-8")
        assert search.index_file(str(source)) == 1

    with closing(search._open_db()) as conn:
        # Reproduce a database built before digest invalidation was introduced.
        conn.execute("DROP TRIGGER invalidate_indexed_digest")
        before = conn.execute("SELECT * FROM indexed_digests ORDER BY json_path").fetchall()
        first.write_text('[{"text":"After"}]', encoding="utf-8")
        conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY
                            if action == sqlite3.SQLITE_CREATE_TRIGGER else sqlite3.SQLITE_OK)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            search.index_file(str(first), conn=conn)
        conn.set_authorizer(None)
        assert conn.execute("SELECT * FROM indexed_digests ORDER BY json_path").fetchall() == before
        assert search.search("Before", conn=conn)
        assert search.index_file(str(first), conn=conn) == 1
        assert search.search("Second", conn=conn)
        assert search.index_file(str(other), conn=conn) == 1
        assert search.index_file(str(first), conn=conn) == 0
