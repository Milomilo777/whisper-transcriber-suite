"""A completed clip does not complete or supersede the whole recording."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.services.transcription_service import TranscriptionService
from core import _checkpoint as cp, transcriber as tr
from core.history import HistoryDB
from core.task import task_run_options
from tests.core.test_hard_worker_death_resume import _app_task, _kill, _save
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)
from tests.core.test_worker_lifecycle_c251b import _app


def _finish_clip(case, db, monkeypatch):
    clip = output_task(case)
    clip.clip_start, clip.clip_end = 1.5, 2.2
    row = db.insert_transcription(clip.file_path, run_options=task_run_options(clip))
    install_model(monkeypatch, [Segment(0., .5, "clip only", [])], duration=.7)
    tr.transcribe(clip)
    assert len(clip.output_paths) == 3
    assert db.finish_transcription(row, "finished", output_paths=clip.output_paths)
    return clip


def test_killed_worker_cannot_claim_a_second_windows_finished_clip(endpoint_case, monkeypatch, tmp_path):
    case = endpoint_case
    worker = output_task(case)
    receipt = _save(worker)
    whole = _app_task(case, worker.run_id)
    path = tmp_path / "history.db"
    with HistoryDB(path) as db, HistoryDB(path) as other:
        db.mark_interrupted_on_launch()
        other.mark_interrupted_on_launch()
        whole.history_id = db.insert_transcription(whole.file_path)
        whole._pre_dispatch_outputs = TranscriptionService(_app())._snapshot_previous_outputs(whole)
        clip = _finish_clip(case, other, monkeypatch)
        assert cp.has_resume_checkpoint(whole.file_path, receipt)
        shown = []
        _kill(monkeypatch, whole, history=db, show_last_result=shown.append,
              note_job_success=Mock(), offer_first_file_result=Mock())
        rows = db.list_transcriptions()
        assert rows[0]["output_paths"] == clip.output_paths
        assert rows[1]["status"] == "error", ("claimed clip", rows[1]["output_paths"] == clip.output_paths)
        assert not rows[1]["output_paths"] and not shown
        assert whole.resume_checkpoint_id == receipt


def test_inference_excludes_an_earlier_still_running_writer_but_accepts_reported_files(tmp_path):
    source = tmp_path / "talk.wav"
    source.touch()
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(str(source))
        task = _app_task(SimpleNamespace(audio=source), "0123456789abcdef")
        task.history_id = db.insert_transcription(str(source))
        service = TranscriptionService(_app(history=db))
        paths = [str(source.with_suffix("." + fmt)) for fmt in task.output_formats]
        for path in paths:
            with open(path, "w", encoding="utf-8") as output:
                output.write("saved")
        assert not service._are_outputs_complete(task)
        assert task.output_paths is None
        task.output_paths = paths
        assert service._are_outputs_complete(task)


def test_inference_distinguishes_immediate_reruns_from_overlapping_writers(tmp_path, monkeypatch):
    source = str(tmp_path / "talk.wav")
    first = str(tmp_path / "talk.srt")
    second = str(tmp_path / "talk (1).srt")
    monkeypatch.setattr("core.history.time.time", lambda: 100)
    with HistoryDB(tmp_path / "history.db") as db:
        older = db.insert_transcription(source)
        db.finish_transcription(older, "finished", [first])
        current = db.insert_transcription(source)
        assert db.can_infer_outputs(current, [second], (first,))
        assert not db.can_infer_outputs(current, [second], ())
        later = db.insert_transcription(source, started_at=101)
        db.finish_transcription(current, "finished", [second])
        assert not db.can_infer_outputs(later, [first], ())
        assert db.can_infer_outputs(later, [str(tmp_path / "talk (2).srt")], ())


def test_old_export_reappearing_under_an_alias_cannot_be_claimed(tmp_path):
    old = tmp_path / "old" / "talk.srt"
    old.parent.mkdir()
    old.write_text("old", encoding="utf-8")
    path = tmp_path / "talk.srt"
    path.hardlink_to(old)
    with HistoryDB(tmp_path / "history.db") as db:
        previous = db.insert_transcription(str(tmp_path / "old" / "talk.wav"))
        db.finish_transcription(previous, "finished", [str(old)])
        current = db.insert_transcription(str(tmp_path / "talk.wav"))
        assert not db.can_infer_outputs(current, [str(path)], ())
