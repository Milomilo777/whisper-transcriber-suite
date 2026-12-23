"""A damaged index is rebuilt; it does not cost the user the History."""
from __future__ import annotations

import sqlite3

from core.history import HistoryDB


def test_index_only_damage_keeps_every_row(tmp_path):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        for number in range(150):  # more damage than one integrity report lists
            db.insert_download(f"u{number}")
    conn = sqlite3.connect(path)
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='idx_downloads_status'").fetchone()[0]
    conn.execute("PRAGMA writable_schema=ON")
    # The index keeps its old entries while its definition now names another column.
    conn.execute("UPDATE sqlite_master SET sql=? WHERE name='idx_downloads_status'",
                 (sql.replace("(status)", "(url)"),))
    conn.commit()
    conn.close()

    with HistoryDB(path) as db:
        assert len(db.list_downloads(limit=1000)) == 150
    assert not list(tmp_path.glob("history.db.corrupt.*"))
