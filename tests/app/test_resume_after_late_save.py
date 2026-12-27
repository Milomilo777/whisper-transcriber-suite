"""The worker of a killed app can save once more while the next start asks "Resume it now?"."""
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from core import _checkpoint as cp
from core.history import HistoryDB
from core.task import TranscriptionTask, task_run_options


@pytest.mark.parametrize("saver", ["same run", "other run", "gone"])
def test_a_save_during_the_question_is_resumed_or_reported(tmp_path, monkeypatch, saver):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    media = tmp_path / "گفت‌وگو.wav"
    media.write_bytes(b"source")
    job = TranscriptionTask(str(media))
    job.run_id = "b" * 16

    def save(receipt, owner, end):
        return cp.write_checkpoint(
            str(media), backend="faster_whisper", model_name="tiny", language="en", language_probability=0.99,
            cfg_fingerprint="test", last_end_time=end, segments=[{"start": 0.0, "end": end, "text": "kept"}],
            checkpoint_time=time.time(), resume_id=receipt, owner_run_id=owner)

    saved = save("1" * 32, job.run_id, 1.0)

    def answer(*args, **kwargs):
        if saver == "gone":
            saved.unlink()
        else:
            save("2" * 32, job.run_id if saver == "same run" else "c" * 16, 2.0)
        return True

    monkeypatch.setattr(ui.messagebox, "askyesno", answer)
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(str(media), started_at=int(time.time()), model="tiny",
                                run_options=task_run_options(job, dispatched=True))
        db.mark_interrupted()
        app = SimpleNamespace(history=db, queue=[], log=Mock(), refresh=Mock(),
                              _when_worker_ready=lambda ready, **kw: ready())
        ui.App._maybe_offer_crash_resume(app)
        said = [str(call.args[0]) for call in app.log.call_args_list]
        told = [line for line in said if "Could not resume the saved part. Add the file again." in line]
        if saver == "same run":
            task, = app.queue
            assert task.resume and task.resume_from_checkpoint == "2" * 32
            assert not told
        else:
            assert not app.queue
            assert len(told) == 1
            assert db.list_interrupted_transcriptions()  # asked again at the next start
