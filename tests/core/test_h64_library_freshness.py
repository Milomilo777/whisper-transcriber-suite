"""Reindex must notice a changed JSON even on a fast filesystem."""
import json
import os

from core import history, search


def test_reindex_drops_a_name_corrected_within_half_a_second(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    transcript = tmp_path / "meeting.json"

    def revision(name, stamp):
        transcript.write_text(json.dumps([{"start": 1, "end": 2, "text": name}]), encoding="utf-8")
        os.utime(transcript, (stamp, stamp))

    revision("Alice", 1_700_000_000)
    before = transcript.stat()
    with history.HistoryDB() as db:
        row = db.insert_transcription(str(tmp_path / "meeting.wav"))
        assert db.finish_transcription(row, "finished", [str(transcript)])
    assert search.reindex_all_history() == 1
    assert search.search("Alice")

    revision("Grace", 1_700_000_000.25)
    assert transcript.stat().st_size == before.st_size
    assert transcript.stat().st_mtime != before.st_mtime
    assert search.reindex_all_history() == 1
    assert search.reindex_all_history() == 1
    assert (search.search("Alice"), [hit.text for hit in search.search("Grace")]) == ([], ["Grace"])
