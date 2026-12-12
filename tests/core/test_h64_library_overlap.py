"""Deterministically interleave two Search windows around the file read."""
import json

from core import history, search


def test_old_reindex_cannot_undo_a_completed_newer_reindex(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    source = tmp_path / "meeting.json"

    def save(text):
        source.write_text(json.dumps([{"start": 0, "end": 1, "text": text}]), encoding="utf-8")

    save("draft")
    with history.HistoryDB() as db:
        row = db.insert_transcription(str(tmp_path / "meeting.wav"))
        assert db.finish_transcription(row, "finished", [str(source)])

    read = search._read_segments
    seen_in_second_window = []

    def pause_first_window(path):
        old = read(path)
        monkeypatch.setattr(search, "_read_segments", read)
        save("approved revision")
        search.reindex_all_history()
        seen_in_second_window.extend(hit.text for hit in search.search("approved"))
        return old

    monkeypatch.setattr(search, "_read_segments", pause_first_window)
    assert search.reindex_all_history() == 1
    assert seen_in_second_window == ["approved revision"]
    assert [hit.text for hit in search.search("approved")] == seen_in_second_window
    assert search.search("draft") == []
    assert search.index_file(str(source)) == 0
