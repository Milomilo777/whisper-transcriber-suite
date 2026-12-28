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
        old = db.insert_transcription(str(tmp_path / "old.wav"), started_at=1)
        assert db.finish_transcription(old, "finished", [str(result)])
        (tmp_path / "talk (1).wav").write_bytes(b"different recording")
        assert search.reindex_all_history() == 1
        hits = search.search("attendance")
        assert [hit.json_path for hit in hits] == [str(result)]
        opened = []

        def open_without_window(master, json_path, *, media_path=None, **kwargs):
            assert kwargs.get("allow_media_guess") is False
            opened.append(media_path)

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
        dialog._master_window.history = None
        search_dialog.SearchDialog._open_selected(dialog)
        assert opened[-1] is None


def test_play_is_offered_once_search_finds_the_recording_without_vlc(tmp_path):
    source = tmp_path / "talk.wav"
    source.write_bytes(b"original")
    states, loaded, enabled, ticks = [], [], [], []
    window = SimpleNamespace(
        _comparison_repair_path=None, _comparison_media_path=None, segments=[], media_path=None,
        _refresh_media_label=lambda: None, vlc_player=None, vlc_mod=None, play_btn=SimpleNamespace(state=states.append),
        _load_media=lambda: loaded.append(window.media_path), _set_transport_enabled=enabled.append,
        _update_position=lambda: ticks.append(True), _fit_recording=lambda: None)
    window._init_vlc_player = transcript_viewer.TranscriptViewer._init_vlc_player.__get__(window)
    transcript_viewer.TranscriptViewer._use_search_source(window, str(source))
    assert window.media_path == str(source) and states == [["!disabled"]]
    assert loaded == [str(source)] and enabled == [True] and ticks == [True]

    # A zero-byte recording must not enable transport or start the sound clock.
    source.write_bytes(b"")
    window._init_vlc_player()
    assert states == [["!disabled"]] and loaded == [str(source)] and enabled == [True] and ticks == [True]


def test_search_changes_guessed_playback_without_losing_viewer_edits(tmp_path, monkeypatch):
    from types import MethodType

    source = tmp_path / "talk.wav"
    source.write_bytes(b"original")
    result = tmp_path / "talk (1).json"
    result.write_text("[]", encoding="utf-8")
    played = []
    player = SimpleNamespace(stop=lambda: played.append("stop"), set_media=played.append)
    noop = lambda *args, **kwargs: None
    window = SimpleNamespace(
        winfo_exists=lambda: True, deiconify=noop, lift=noop, focus_force=noop,
        media_path=str(tmp_path / "talk (1).wav"), _comparison_repair_path=None,
        _comparison_media_path=None, _dirty=True, segments=[{"text": "unsaved"}],
        _refresh_media_label=noop, vlc_player=player, play_btn=SimpleNamespace(configure=noop),
        _load_media=lambda: player.set_media(window.media_path), _vlc_bind_pending=False, _fit_recording=noop,
        _export_running=False, _disk_stamp=transcript_viewer._file_stamp(str(result)),
        _scan_siblings=noop,
    )
    window._use_search_source = MethodType(transcript_viewer.TranscriptViewer._use_search_source, window)
    monkeypatch.setitem(transcript_viewer._OPEN_VIEWERS, transcript_viewer._viewer_key(str(result)), window)
    transcript_viewer.open_viewer(None, str(result), media_path=str(source), allow_media_guess=False)
    assert window.media_path == window._comparison_media_path == str(source)
    assert played == ["stop", str(source)]
    assert window._dirty and window.segments == [{"text": "unsaved"}]
