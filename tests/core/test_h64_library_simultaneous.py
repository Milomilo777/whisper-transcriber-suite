"""Open a real indexed hit in a headless stand-in for an existing viewer."""
import json
from types import MethodType, SimpleNamespace

from app.dialogs import search_dialog, transcript_viewer as viewer
from core import search


def test_open_at_result_selects_the_matching_speaker_when_starts_tie(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    source = tmp_path / "cross-talk.json"
    segments = [
        {"speaker": "A", "start": 5, "end": 6, "text": "Approved"},
        {"speaker": "B", "start": 5, "end": 7, "text": "Wait"},
    ]
    source.write_text(json.dumps(segments), encoding="utf-8")
    assert search.index_file(str(source)) == 2
    hits = search.search("Approved")
    assert [hit.segment_index for hit in hits] == [0]
    selected = []

    def noop(*args):
        pass

    window = SimpleNamespace(
        winfo_exists=lambda: True, deiconify=noop, lift=noop, focus_force=noop,
        segments=segments, _seek_to=noop, _set_active_segment=noop,
        tree=SimpleNamespace(exists=lambda item: True, selection_set=selected.append,
                             focus=noop, see=noop),
    )
    window._select_segment_near = MethodType(viewer.TranscriptViewer._select_segment_near, window)
    monkeypatch.setitem(viewer._OPEN_VIEWERS, viewer._viewer_key(str(source)), window)
    dialog = SimpleNamespace(_master_window=None, tree=SimpleNamespace(focus=lambda: "0"), _hits=hits)

    search_dialog.SearchDialog._open_selected(dialog)

    assert selected == ["0"]
    window._select_segment_near(5, 99)
    assert selected == ["0", "1"]
