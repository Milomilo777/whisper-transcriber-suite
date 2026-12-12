"""Clearing Recent files should dismiss past entries, including a past use of today's input."""

from types import SimpleNamespace
from unittest.mock import Mock

from app import app as main
from core.history import HistoryDB


def test_transcribing_a_cleared_path_again_returns_it_to_recent(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "save_config", lambda config: None)
    db = HistoryDB(tmp_path / "history.db")
    path = tmp_path / "meeting.wav"
    path.touch()
    menu = Mock()
    app = SimpleNamespace(history=db, app_config={}, _recent_menu=menu, _clear_recent=Mock())

    def listed():
        menu.reset_mock()
        main.App._populate_recent_menu(app)
        return any(path.name in c.kwargs["label"] for c in menu.add_command.call_args_list)

    try:
        db.finish_transcription(db.insert_transcription(str(path)), "finished")
        assert listed()
        main.App._clear_recent(app)
        app.app_config = dict(app.app_config)
        assert not listed()
        db.finish_transcription(db.insert_transcription(str(path)), "finished")
        assert listed()
        main.App._clear_recent(app)
        assert not listed()
    finally:
        db.close()


def test_legacy_clear_hides_only_existing_rows_after_upgrade(tmp_path, monkeypatch):
    saved = []
    monkeypatch.setattr(main, "save_config", lambda cfg: saved.append(dict(cfg)))
    path = str(tmp_path / "lecture.wav")
    with HistoryDB(tmp_path / "history.db") as db:
        previous = db.insert_transcription(path)
        db.finish_transcription(previous, "finished")
        config = {"recent_files_dismissed": [path]}
        main._migrate_recent_dismissals(config, db)
        assert saved[0]["recent_files_dismissed_through"] == previous
        menu = Mock()
        app = SimpleNamespace(history=db, app_config=saved[0], _recent_menu=menu, _clear_recent=Mock())
        main.App._populate_recent_menu(app)
        assert not menu.add_separator.called
        db.finish_transcription(db.insert_transcription(path), "finished")
        main.App._populate_recent_menu(app)
        menu.add_separator.assert_called_once()
