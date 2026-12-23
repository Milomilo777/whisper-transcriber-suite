"""A damaged search index is rebuilt, and a result shows its match."""
from __future__ import annotations

import json
import sqlite3

from app.dialogs.search_dialog import text_from_match
from core import history, search


def _library(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    with history.HistoryDB() as db:
        for number in range(20):
            path = tmp_path / f"talk{number}.json"
            path.write_text(json.dumps(
                [{"start": i, "end": i + 1, "text": f"hello talk {number} line {i} " * 3} for i in range(40)],
            ), encoding="utf-8")
            row = db.insert_transcription(str(tmp_path / f"talk{number}.mp3"))
            db.finish_transcription(row, "finished", [str(path)])
    return tmp_path / "search.db"


def test_damaged_index_pages_are_rebuilt(tmp_path, monkeypatch):
    index = _library(tmp_path, monkeypatch)
    total = search.reindex_all_history()
    with sqlite3.connect(index) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.close()
    with open(index, "r+b") as stream:  # the header page stays readable
        for offset in range(page * 2, index.stat().st_size, page * 3):
            stream.seek(offset)
            stream.write(bytes(page))

    assert search.reindex_all_history() == total
    assert search.search("hello")


def test_a_locked_index_is_not_deleted(tmp_path, monkeypatch):
    index = _library(tmp_path, monkeypatch)
    search.reindex_all_history()
    before = index.stat().st_ino

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(search.sqlite3, "connect", locked)
        search._drop_damaged_index(index)
    assert index.stat().st_ino == before and search.search("hello")


def test_a_result_shows_a_match_spelled_with_other_letters():
    # Arabic kaf in the query, Persian keheh in the line: search finds it, so the column must show it.
    line = "یک دو سه چهار پنج شش هفت هشت نه ده " * 3 + "کتاب تازه"
    assert search.folded_contains(line, "كتاب")
    shown = text_from_match(line, "كتاب")
    assert shown.startswith("… ") and shown.index("کتاب") <= 40
