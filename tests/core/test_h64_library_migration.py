"""A delayed legacy import must not supersede a current checkpoint."""
import time

from core import _checkpoint as cp
from core.history import HistoryDB, import_legacy_history


def test_imported_older_finish_does_not_hide_a_newer_resume(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    old = tmp_path / "old.db"
    current = tmp_path / "current.db"
    media = tmp_path / "talk.wav"
    media.write_bytes(b"media")
    source = str(media)
    receipt = "a" * 32
    with HistoryDB(old) as db:
        first = db.insert_transcription(source, started_at=100)
        assert db.finish_transcription(first, "finished")
        with db._conn:
            db._conn.execute("UPDATE transcriptions SET finished_at=200")
    with HistoryDB(current) as db:
        second = db.insert_transcription(source, started_at=300)
        assert first == second
        cp.write_checkpoint(
            source, backend="faster_whisper", model_name="tiny", language="en",
            language_probability=1, cfg_fingerprint="test", last_end_time=1,
            segments=[{"text": "progress", "start": 0, "end": 1}],
            checkpoint_time=time.time(), resume_id=receipt, owner_run_id="b" * 16,
        )
        assert db.finish_transcription(second, "error", run_options={"resume_checkpoint_id": receipt})
        assert [r["id"] for r in db.list_resumable_transcription_failures()] == [second]

    import_legacy_history(old, current, "legacy-source")
    with HistoryDB(current) as db:
        assert len(db.list_transcriptions()) == 2
        assert cp.has_resume_checkpoint(source, receipt)
        assert [r["id"] for r in db.list_resumable_transcription_failures()] == [second]
        newer = db.insert_transcription(source, started_at=300)
        assert db.finish_transcription(newer, "finished")
        assert db.list_resumable_transcription_failures() == []


def test_interrupted_attempts_with_remapped_ids_keep_their_order(tmp_path):
    old, current = tmp_path / "old.db", tmp_path / "current.db"
    with HistoryDB(old) as db:
        db.insert_transcription("talk.wav", started_at=100)
        db.mark_interrupted()
    with HistoryDB(current) as db:
        db.insert_transcription("talk.wav", started_at=300)
        db.mark_interrupted()
    import_legacy_history(old, current, "delayed")
    with HistoryDB(current) as db:
        assert [r["started_at"] for r in db.list_interrupted_transcriptions()] == [300, 100]
