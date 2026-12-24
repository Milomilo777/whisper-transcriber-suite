"""A Resume refused before it reached a worker keeps what it was to continue.

The new row replaces the old one as soon as it is queued. Without the receipt the refused
row offered no Resume, although the saved progress was untouched.
"""
import pytest

from app.app import App
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app, _svc


@pytest.mark.parametrize("why", ["drive unplugged", "model changed"])
def test_a_refused_resume_can_be_resumed_again(tmp_path, why):
    audio = tmp_path / "talk.wav"
    task = TranscriptionTask(str(audio))
    task.resume, task.resume_from_checkpoint = True, "1" * 32
    app = _app(output_formats=None)
    if why == "drive unplugged":
        task.source_identity = (1, 2, 3)  # the file added earlier is not there now
    else:
        audio.write_bytes(b"audio")
        task.queue_selection = ("faster_whisper", "another model")
    app.queue.append(task)

    service = _svc(app)
    service.start_worker()
    app.workers[0]["ready"] = True
    service.dispatch_waiting()

    assert task.status == "error"
    assert App._task_has_checkpoint(app, task)
    assert task.resume_checkpoint_id == "1" * 32
