"""A clock correction must not make the previous run complete a retry."""

import pytest

from core import history
from core.history import HistoryDB, import_legacy_history


@pytest.mark.parametrize("queued", [False, True])
@pytest.mark.parametrize("finish_first", [False, True])
def test_resume_uses_dispatch_order_after_clock_rollback(tmp_path, queued, finish_first):
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        waiting = 0
        if queued:
            waiting, = db.record_waiting_batch([("talk.wav", "", "transcribe", {})])
        options = {"output_formats": ["txt"]}
        first = db.insert_transcription("talk.wav", started_at=3900, run_options=options)
        if finish_first:
            assert db.finish_transcription(first, "finished")
        second = db.insert_transcription("talk.wav", started_at=300, waiting_id=waiting, run_options=options)
        if not finish_first:
            assert db.finish_transcription(second, "finished")
    with HistoryDB(path) as db:
        assert db.mark_interrupted_on_launch() == 1
        row, = db.list_interrupted_transcriptions()
        assert row["id"] == (second if finish_first else first)
        assert bool(row["has_matching_finished_run"]) is (not finish_first)


def test_imported_dispatch_order_is_not_local(tmp_path):
    old, current = tmp_path / "old.db", tmp_path / "current.db"
    with HistoryDB(old) as db:
        db.insert_transcription("other.wav", started_at=50)
        earlier = db.insert_transcription("talk.wav", started_at=3900)
        assert db.finish_transcription(earlier, "finished")
    with HistoryDB(current) as db:
        db.insert_transcription("talk.wav", started_at=300)
        assert db.mark_interrupted() == 1
    import_legacy_history(old, current, "delayed")
    with HistoryDB(current) as db:
        row, = db.list_interrupted_transcriptions()
        assert not row["has_matching_finished_run"]


def test_imported_attempt_keeps_time_fallback_after_id_reuse(tmp_path):
    old, current = tmp_path / "old.db", tmp_path / "current.db"
    with HistoryDB(old) as db:
        db.insert_transcription("talk.wav", started_at=100)
        assert db.mark_interrupted() == 1
        finished = db.insert_transcription("talk.wav", started_at=200)
        assert db.finish_transcription(finished, "finished")
    with HistoryDB(current) as db:
        discarded = db.insert_transcription("other.wav")
        with db._conn:
            db._conn.execute("DELETE FROM transcriptions WHERE id=?", (discarded,))
    import_legacy_history(old, current, "delayed")
    with HistoryDB(current) as db:
        row, = db.list_interrupted_transcriptions()
        assert row["id"] == discarded
        assert row["has_matching_finished_run"]


@pytest.mark.parametrize("read_first", [False, True])
def test_locked_upgrade_retries_on_first_dispatch_or_resume_scan(tmp_path, monkeypatch, read_first):
    path = tmp_path / "history.db"
    schema = history.SCHEMA
    start = schema.index("CREATE TABLE IF NOT EXISTS local_dispatches")
    end = schema.index("CREATE TABLE IF NOT EXISTS transcript_comparisons")
    with monkeypatch.context() as patch:
        patch.setattr(history, "SCHEMA", schema[:start] + schema[end:])
        writer = HistoryDB(path)
    setup = HistoryDB._setup_pragmas

    def no_wait(db):
        setup(db)
        db._conn.execute("PRAGMA busy_timeout=0")

    monkeypatch.setattr(HistoryDB, "_setup_pragmas", no_wait)
    with writer:
        writer._conn.execute("BEGIN IMMEDIATE")
        with HistoryDB(path) as db:
            writer._conn.rollback()
            if read_first:
                assert db.list_interrupted_transcriptions() == []
            job = db.insert_transcription("talk.wav")
            assert db.mark_interrupted() == 1
            row, = db.list_interrupted_transcriptions()
            assert row["id"] == job
