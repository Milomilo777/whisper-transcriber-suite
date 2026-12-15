"""The search dialog promises to reindex the whole history."""
import json

import pytest

from core import search
from core.history import HistoryDB


@pytest.mark.parametrize("already_indexed", [False, True])
def test_reindex_reaches_transcripts_beyond_the_newest_ten_thousand(tmp_path, already_indexed):
    source = tmp_path / "early.json"

    def save(word):
        source.write_text(json.dumps([{"start": 0, "end": 1, "text": word}]), encoding="utf-8")

    save("before")
    with HistoryDB() as history:
        first = history.insert_transcription("early.wav")
        history.finish_transcription(first, "finished", output_paths=[str(source)])
        if already_indexed:
            assert search.reindex_all_history() == 1
            assert len(search.search("before")) == 1
        with history._txn() as conn:
            conn.executemany(
                "INSERT INTO transcriptions(file_path, status, output_paths) VALUES (?, 'finished', ?)",
                ((f"later-{n}.wav", json.dumps([f"later-{n}.txt"])) for n in range(10_000)),
            )

    save("corrected")
    total = search.reindex_all_history()
    assert (total, len(search.search("corrected")), len(search.search("before"))) == (1, 1, 0)


def test_output_pages_release_history_and_ignore_new_inserts(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        with db._txn() as conn:
            conn.executemany(
                "INSERT INTO transcriptions(file_path, status, output_paths) VALUES (?, 'finished', ?)",
                ((f"talk-{n}.wav", "broken" if n == 512 else "[]") for n in range(1025)),
            )
        rows = iter(db.iter_transcription_outputs())
        assert next(rows)["id"] == 1025
        assert not db._write_lock.locked()
        db.insert_transcription("arrived halfway.wav")
        assert [row["id"] for row in rows] == list(range(1024, 0, -1))
