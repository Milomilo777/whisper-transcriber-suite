"""Clearing Recent files should dismiss past entries, including a past use of today's input."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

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


@pytest.mark.parametrize("previous_rows, already_added", [(2, 0), (2, 1), (1, 1), (1, 2)])
def test_rebuilt_history_does_not_inherit_a_clear(tmp_path, monkeypatch, previous_rows, already_added):
    monkeypatch.setattr(main, "save_config", lambda cfg: None)
    path = str(tmp_path / "meeting.wav")
    menu = Mock()
    with HistoryDB(tmp_path / "old.db") as old:
        for _ in range(previous_rows):
            old.finish_transcription(old.insert_transcription(path, started_at=100), "finished")
        app = SimpleNamespace(history=old, app_config={}, _recent_menu=menu, _clear_recent=Mock())
        main.App._clear_recent(app)

    with HistoryDB(tmp_path / "fresh.db") as fresh:
        app.history = fresh
        if already_added:
            fresh.finish_transcription(fresh.insert_transcription(path, started_at=200), "finished")
        if already_added == 2:
            fresh.finish_transcription(fresh.insert_transcription("other.wav", started_at=201), "finished")
        main._migrate_recent_dismissals(app.app_config, fresh)
        if not already_added:
            fresh.finish_transcription(fresh.insert_transcription(path, started_at=200), "finished")
        main.App._populate_recent_menu(app)
        assert any("meeting.wav" in c.kwargs["label"] for c in menu.add_command.call_args_list)


def test_restart_orders_by_finish_before_limit_and_clears_by_id(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "save_config", lambda config: None)
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        ids = [db.insert_transcription(f"{i}.wav", started_at=10 + i) for i in range(22)]
        for rid in ids:
            db.finish_transcription(rid, "finished")
        db._conn.execute("UPDATE transcriptions SET finished_at=100+(id=?)", (ids[0],))
        db._conn.commit()
    with HistoryDB(path) as db:
        assert [r["id"] for r in db.list_transcriptions(limit=2)] == [ids[0], ids[-1]]
        app = SimpleNamespace(history=db, app_config={}, _recent_menu=Mock(), _clear_recent=Mock())
        main.App._populate_recent_menu(app)
        assert app._recent_menu.add_command.call_args_list[0].kwargs["label"].startswith("0.wav")
        main.App._clear_recent(app)
        assert app.app_config["recent_files_dismissed_through"] == ids[-1]
        del app.app_config["recent_files_dismissed_through"]
        main._migrate_recent_dismissals(app.app_config, db)
        assert app.app_config["recent_files_dismissed_through"] == ids[-1]
