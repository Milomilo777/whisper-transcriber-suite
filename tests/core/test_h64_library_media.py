"""A rerun suffix is also a perfectly ordinary part of a media filename."""
import json
from pathlib import Path
from types import SimpleNamespace

from app.dialogs import search_dialog, transcript_viewer
from core import history, search


def test_search_preserves_the_recorded_source_for_a_numbered_json(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    source = tmp_path / "talk.wav"
    source.write_bytes(b"original recording")
    (tmp_path / "talk.json").write_text("[]", encoding="utf-8")
    result = tmp_path / "talk (1).json"
    result.write_text(json.dumps([{"start": 0, "end": 1, "text": "attendance"}]), encoding="utf-8")
    with history.HistoryDB() as db:
        row = db.insert_transcription(str(source))
        assert db.finish_transcription(row, "finished", [str(result)])
        (tmp_path / "talk (1).wav").write_bytes(b"different recording")
        assert search.reindex_all_history() == 1
        hits = search.search("attendance")
        assert [hit.json_path for hit in hits] == [str(result)]
        opened = []

        def open_without_window(master, json_path, *, media_path=None, **kwargs):
            assert kwargs.get("allow_media_guess") is False
            opened.append(media_path or transcript_viewer._find_media_next_to(json_path))

        monkeypatch.setattr(transcript_viewer, "open_viewer", open_without_window)
        dialog = SimpleNamespace(
            _master_window=SimpleNamespace(history=db),
            tree=SimpleNamespace(focus=lambda: "0"),
            _hits=hits,
        )
        search_dialog.SearchDialog._open_selected(dialog)
        assert [Path(path) for path in opened] == [source]
        source.unlink()
        search_dialog.SearchDialog._open_selected(dialog)
        assert [Path(path) for path in opened] == [source, source]
