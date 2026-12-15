"""A missing batch must not starve an older local Resume candidate."""
import json
import time
from types import SimpleNamespace

from app import app
from core import _checkpoint as cp
from core.history import HistoryDB


def test_resume_reaches_the_only_available_checkpoint_beyond_the_first_page(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    media = tmp_path / "meeting.wav"
    media.write_bytes(b"local audio")
    source = str(media)
    receipt = "a" * 32
    cp.write_checkpoint(
        source, backend="faster_whisper", model_name="tiny", language="en",
        language_probability=1, cfg_fingerprint="test", last_end_time=1,
        segments=[{"text": "progress", "start": 0, "end": 1}],
        checkpoint_time=time.time(), resume_id=receipt, owner_run_id="b" * 16,
    )
    prompts = []

    def decline(title, message, **kwargs):
        prompts.append(message)
        return False

    monkeypatch.setattr(app.messagebox, "askyesno", decline)
    with HistoryDB(tmp_path / "history.db") as db:
        first = db.insert_transcription(source, started_at=100)
        assert db.finish_transcription(first, "error", run_options={"resume_checkpoint_id": receipt})
        with db._conn:
            db._conn.executemany(
                "INSERT INTO transcriptions(file_path, status, started_at, run_options) "
                "VALUES (?, 'error', 200, ?)",
                ((str(tmp_path / "offline" / f"{i}.wav"),
                  json.dumps({"resume_checkpoint_id": f"{i + 1:032x}"})) for i in range(1000)),
            )
        assert cp.has_resume_checkpoint(source, receipt)
        page = db.list_resumable_transcription_failures(limit=25)
        assert len(page) == 25 and all(row["id"] != first for row in page)
        app.App._maybe_offer_crash_resume(SimpleNamespace(history=db, _history_owner=True))
        assert len(prompts) == 1
        assert len(db.list_resumable_transcription_failures()) == 1000
