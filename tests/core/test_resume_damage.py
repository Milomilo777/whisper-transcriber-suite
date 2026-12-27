from core.history import HistoryDB


def test_damage_isolated(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        ids = [db.insert_transcription(name, "tiny") for name in ("音.wav", "bad.wav", "می‌روم.wav")]
        db.mark_interrupted()
        with db._conn as conn:
            conn.execute("UPDATE transcriptions SET model=CAST(X'ff' AS TEXT) WHERE id=?", (ids[1],))
        assert [r["id"] for r in db.list_interrupted_transcriptions()] == ids[::-2]
        assert db._conn.text_factory is str


def test_download_despite_history_error(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from app.app import App
    from tests.app.test_download_recovery import seed, window

    with HistoryDB(tmp_path / "history.db") as db:
        seed(window(db), 1)
        db.mark_interrupted_on_launch()
        monkeypatch.setattr(db, "list_interrupted_transcriptions", Mock(side_effect=ValueError))
        ask = Mock(return_value=False)
        monkeypatch.setattr("app.app.messagebox.askyesno", ask)
        App._maybe_offer_crash_resume(window(db))
        ask.assert_called_once()
