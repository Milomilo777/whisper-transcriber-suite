"""A second start may finish a waiting job during the startup question."""
import pytest

from app import app as ui
from core.task import TranscriptionTask, task_run_options
from tests.app.test_waiting_restart import jobs, queue  # noqa: F401


@pytest.mark.parametrize("when", ["during", "after", "verify", "sampled", "failure", "track", "source", "settings", "digest"])
def test_recheck_waiting_offer(queue, tmp_path, monkeypatch, when):
    old = next(jobs(tmp_path))
    old.output_formats = ["txt", "srt"]
    if when == "settings":
        old.task_settings = {"diarization_enabled": True}
    if when == "digest":
        old.source_digest = "a" * 64
    ui._remember_waiting(queue, [old])
    db = queue.history
    db.reorder_waiting([old.history_id])
    db.mark_interrupted()
    incoming = TranscriptionTask(old.file_path)
    incoming.source_identity = old.source_identity if when != "source" else (1, 2, 3)
    incoming.output_formats = old.output_formats
    incoming.audio_track = 1 if when == "track" else None

    def finish():
        incoming.status = "error" if when == "failure" else "finished"
        assert db.finish_transcription(incoming.history_id, incoming.status, language="fa")

    def answer(*args, **kwargs):
        if when in ("sampled", "source", "digest"):
            incoming.source_digest = "b" * 64
        ui._queue_approved(queue, incoming)
        incoming.task_settings = {"diarization_enabled": False}
        incoming.status = "running"
        db.insert_transcription(old.file_path, model="tiny", waiting_id=incoming.history_id,
                                run_options=task_run_options(incoming, dispatched=True))
        if when not in ("after", "verify"):
            finish()
        return True

    def check(work, done):
        result = work()
        if when == "verify" and getattr(queue, "_accepted_crash_resume", False) and incoming.status == "running":
            finish()
        done(result)

    monkeypatch.setattr(ui.messagebox, "askyesno", answer)
    queue._run_input_check = check
    ui.App._maybe_offer_crash_resume(queue)
    if when == "after":
        finish()
    if when in ("failure", "track", "source", "settings", "digest"):
        assert queue.queue[1].waiting_history_id == old.history_id
        return
    assert queue.queue == [incoming]
    queue.queue.clear()
    queue._accepted_crash_resume = False
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: pytest.fail("offered again"))
    ui.App._maybe_offer_crash_resume(queue)
