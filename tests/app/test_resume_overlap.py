"""A newer resume decision survives a No in the older startup question."""
import time

import pytest

from app import app as ui
from core import _checkpoint as cp
from core.task import TranscriptionTask, task_run_options
from tests.app.test_waiting_restart import jobs, queue  # noqa: F401


@pytest.mark.parametrize("claim", ["waiting", "running", "legacy", "finished", "different", "elsewhere"])
def test_declining_startup_preserves_a_claimed_checkpoint(queue, tmp_path, monkeypatch, claim):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    old, other, _ = jobs(tmp_path)
    old.run_id = "a" * 16
    cp.write_checkpoint(old.file_path, backend="faster_whisper", model_name="tiny", language="fa",
                        language_probability=0.99, cfg_fingerprint="test", last_end_time=1.,
                        segments=[{"start": 0., "end": 1., "text": "kept"}], checkpoint_time=time.time(),
                        resume_id="1" * 32, owner_run_id=old.run_id)
    queue.history.insert_transcription(old.file_path, run_options=task_run_options(old, dispatched=True))
    queue.history.mark_interrupted()

    def decline(*args, **kwargs):
        task = TranscriptionTask(other.file_path if claim == "elsewhere" else old.file_path)
        task.status = claim if claim in ("running", "finished") else "waiting"
        task.resume = True
        if claim == "legacy":
            task.resume_offer_token = cp.checkpoint_offer_token(old.file_path)
        else:
            task.resume_from_checkpoint = ("2" if claim == "different" else "1") * 32
        queue.queue.append(task)
        return False

    monkeypatch.setattr(ui.messagebox, "askyesno", decline)
    ui.App._maybe_offer_crash_resume(queue)
    assert not queue.history.list_interrupted_transcriptions()
    assert cp.has_resume_checkpoint(old.file_path, "1" * 32) == (claim in ("waiting", "running", "legacy"))
