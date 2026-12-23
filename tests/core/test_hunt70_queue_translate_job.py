"""English translation of a file is another job than its transcription."""

from __future__ import annotations

from types import MethodType, SimpleNamespace

import pytest

from app import app as ui
from app.domain.tasks import VideoDownloadTask
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app


def _job(path, whisper_task="transcribe", status="waiting"):
    task = TranscriptionTask(str(path))
    task.whisper_task = whisper_task
    task.status = status
    return task


@pytest.fixture
def media(tmp_path):
    path = tmp_path / "talk.wav"
    path.write_bytes(b"audio")
    return path


@pytest.mark.parametrize("queued, new, same", [
    ("transcribe", "translate", False),
    ("translate", "transcribe", False),
    ("translate", "translate", True),
    ("transcribe", "transcribe", True),
])
def test_task_kind_is_part_of_the_job(media, queued, new, same):
    app = SimpleNamespace(queue=[_job(media, queued, "running")])

    assert ui.App._same_job_active(app, _job(media, new)) is same
    # Re-run, Resume and repair of an ended row.
    assert ui.App._active_dup_in_queue(app, str(media), rerun=_job(media, new, "error")) is same
    assert ui._only_other_kind_active(app.queue, _job(media, new, "error")) is (not same)
    # A watched folder takes any active job for the file.
    assert ui.App._active_dup_in_queue(app, str(media)) is True


def test_downloaded_file_is_translated_while_it_waits_for_transcription(media):
    app = _app(refresh_download_queue=lambda: None, _warn_english_only=lambda *a: None,
               _when_worker_ready=lambda enqueue, **kw: enqueue())
    app.queue.append(_job(media))
    app._same_job_active = MethodType(ui.App._same_job_active, app)
    row = VideoDownloadTask("https://example.org/v", str(media.parent), "Best", "best")
    row.status, row.translate_to_english = "finished", True

    ui.App.enqueue_transcription_from_download(app, str(media), "en", row)

    assert [t.whisper_task for t in app.queue] == ["transcribe", "translate"]
    assert row.transcription_task is app.queue[1]


def test_comparison_in_english_goes_in_beside_the_transcription(media, tmp_path, monkeypatch):
    app = _app(app_config={}, history=None, show_task_in_queue=lambda task: None,
               _selected_transcribe_language=lambda: None,
               _confirm_english_only_model=lambda **kw: True,
               _ensure_transcribe_ready=lambda: True,
               _translate_unsupported_reason=lambda: "")
    app.queue.append(_job(media))
    app._same_job_active = MethodType(ui.App._same_job_active, app)
    errors = []
    monkeypatch.setattr(ui, "show_error", lambda *a, **kw: errors.append(a))

    assert ui.App.queue_transcript_comparison(
        app, str(media), str(tmp_path / "talk.json"), {"translate_to_english": True}), errors
    assert [t.whisper_task for t in app.queue] == ["transcribe", "translate"]


@pytest.mark.parametrize("first_started", [False, True])
def test_both_jobs_of_a_file_come_back_after_a_restart(media, tmp_path, monkeypatch, first_started):
    waiting = [(str(media), "", "transcribe", {}), (str(media), "", "translate", {})]
    with HistoryDB(tmp_path / "history.db") as db:
        if first_started:
            db.insert_transcription(str(media))
            waiting = waiting[1:]
        db.record_waiting_batch(waiting)
        db.mark_interrupted()
        app = _app(history=db, app_config={}, _when_worker_ready=lambda enqueue, **kw: enqueue())
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)

        ui.App._maybe_offer_crash_resume(app)

        assert sorted(t.whisper_task for t in app.queue) == ["transcribe", "translate"]
