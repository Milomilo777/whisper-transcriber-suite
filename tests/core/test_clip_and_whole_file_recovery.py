"""A completed clip does not complete or supersede the whole recording."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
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
        rows = db.list_transcriptions(by_id=True)
        assert rows[0]["output_paths"] == clip.output_paths
        assert rows[1]["status"] == "error", ("claimed clip", rows[1]["output_paths"] == clip.output_paths)
        assert not rows[1]["output_paths"] and not shown
        assert whole.resume_checkpoint_id == receipt


def test_worker_exit_without_history_does_not_promote_a_second_windows_clip(endpoint_case, monkeypatch, tmp_path):
    worker = output_task(endpoint_case)
    receipt = _save(worker)
    whole = _app_task(endpoint_case, worker.run_id)
    whole._pre_dispatch_outputs = ()
    with HistoryDB(tmp_path / "other.db") as other:
        _finish_clip(endpoint_case, other, monkeypatch)
    _kill(monkeypatch, whole, history=None, note_job_success=Mock(), offer_first_file_result=Mock())
    assert whole.status == "error" and whole.resume_checkpoint_id == receipt
    assert not whole.output_paths


def test_held_output_claim_is_not_a_finished_copy(tmp_path):
    from pathlib import Path

    source = tmp_path / "talk.wav"
    source.touch()
    task = _app_task(SimpleNamespace(audio=source), "0123456789abcdef")
    task.output_formats = ["json"]
    output = source.with_suffix(".json")
    output.write_bytes(b'[{"text": "unfinished')
    Path(tr._output_claim_path(str(output))).touch()
    with HistoryDB(tmp_path / "history.db") as db:
        task.history_id = db.insert_transcription(str(source))
        assert not TranscriptionService(_app(history=db))._are_outputs_complete(task)
    assert task.output_paths is None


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


def test_unreported_subfolder_writer_prevents_inference(tmp_path):
    folder = tmp_path / "transcripts"
    folder.mkdir()
    a, b = folder / "talk.wav", tmp_path / "talk.mp3"
    a.touch()
    b.touch()
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription(str(a))
        db.insert_transcription(str(tmp_path / "unrelated" / "other.wav"))
        expected = [str(folder / "talk.json")]
        assert db.can_infer_outputs(row, expected, ())
        db.insert_transcription(str(b))
        written = tr._write_outputs(str(b.with_suffix("")),
                                    [{"start": 0.0, "end": 1.0, "text": "B alone"}], str(b),
                                    formats=["json"], template="transcripts/{base}.{ext}")
        assert written == expected
        assert not db.can_infer_outputs(row, written, ())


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


def test_restart_still_offers_whole_file_after_a_later_clip(endpoint_case, monkeypatch, tmp_path):
    case = endpoint_case
    worker = output_task(case)
    receipt = _save(worker)
    whole = _app_task(case, worker.run_id)
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        whole.history_id = db.insert_transcription(whole.file_path)
        _kill(monkeypatch, whole, history=db)
        assert whole.resume_checkpoint_id == receipt
        assert db.list_resumable_transcription_failures()
        _finish_clip(case, db, monkeypatch)
    with HistoryDB(path) as reopened:
        assert cp.has_resume_checkpoint(whole.file_path, receipt)
        app = _app(history=reopened, _when_worker_ready=lambda enqueue, **kw: enqueue())
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
        ui.App._maybe_offer_crash_resume(app)
        assert [t.resume_from_checkpoint for t in app.queue] == [receipt]


def test_declining_an_interrupted_clip_cannot_archive_the_whole_file_checkpoint(
    endpoint_case, monkeypatch, tmp_path,
):
    worker = output_task(endpoint_case)
    receipt = _save(worker)
    whole = _app_task(endpoint_case, worker.run_id)
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        whole.history_id = db.insert_transcription(whole.file_path)
        _kill(monkeypatch, whole, history=db)
        assert whole.resume_checkpoint_id == receipt
        clip = output_task(endpoint_case)
        clip.clip_end = 1.
        row = db.insert_transcription(clip.file_path, run_options=task_run_options(clip))
        db.mark_transcriptions_closed_by_user([row])

    with HistoryDB(path) as reopened:
        assert cp.has_resume_checkpoint(whole.file_path, receipt)
        app = _app(history=reopened)
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: False)
        ui.App._maybe_offer_crash_resume(app)
        assert cp.has_resume_checkpoint(whole.file_path, receipt), "declining a clip moved whole-file progress"


@pytest.mark.parametrize("answer", [True, False])
def test_interrupted_clip_alone_never_uses_whole_file_progress(endpoint_case, monkeypatch, tmp_path, answer):
    worker = output_task(endpoint_case)
    receipt = _save(worker)
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription(worker.file_path, run_options={"clip_start": 1.5})
        db.mark_transcriptions_closed_by_user([row])
        app = _app(history=db, _when_worker_ready=lambda enqueue, **kw: enqueue())
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: answer)
        ui.App._maybe_offer_crash_resume(app)
        if answer:
            task, = app.queue
            assert task.clip_start == 1.5 and not task.resume
        assert cp.has_resume_checkpoint(worker.file_path, receipt)


def test_later_whole_run_still_supersedes_resume_after_clip(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription("talk.wav")
        db.finish_transcription(row, "error", run_options={"resume_checkpoint_id": "a" * 32})
        db.insert_transcription("talk.wav", run_options={"clip_end": 10.0})
        assert db.list_resumable_transcription_failures()
        db.insert_transcription("talk.wav", run_options={"clip_start": 0})
        assert not db.list_resumable_transcription_failures()


def test_interrupted_whole_file_with_progress_precedes_a_newer_clip(endpoint_case, monkeypatch, tmp_path):
    worker = output_task(endpoint_case)
    receipt = _save(worker)
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(worker.file_path)
        db.insert_transcription(worker.file_path, run_options={"clip_end": 1.0})
        db.mark_interrupted()
        app = _app(history=db, _when_worker_ready=lambda enqueue, **kw: enqueue())
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
        ui.App._maybe_offer_crash_resume(app)
        task, = app.queue
        assert task.resume and task.clip_end is None
        assert cp.has_resume_checkpoint(worker.file_path, receipt)

@pytest.mark.parametrize("label", ["می‌شود", "中文", "English"])
def test_foreign_output_is_only_found(tmp_path, monkeypatch, label):
    from shutil import copyfile
    from pathlib import Path

    source = tmp_path / (label + ".mp3")
    copyfile(Path("assets/sample_clip.mp3"), source)
    with HistoryDB(tmp_path / "history.db") as db:
        task = _app_task(SimpleNamespace(audio=source), "0123456789abcdef")
        task.output_formats = ["srt"]
        task.history_id = db.insert_transcription(task.file_path)
        task._pre_dispatch_outputs = TranscriptionService(_app())._snapshot_previous_outputs(task)
        path = source.with_suffix(".srt")
        path.write_text(label, encoding="utf-8")
        shown = []
        _kill(monkeypatch, task, history=db, show_last_result=shown.append,
              note_job_success=Mock(), offer_first_file_result=Mock())
        row = db.list_transcriptions()[0]
        assert row["status"] == "error" and not shown
        assert not row["output_paths"] and "found" in row["error"].lower()
        assert str(path) in row["error"]


@pytest.mark.parametrize("change", ["none", "replaced", "other-run"])
def test_publication_proves_only_this_workers_bytes(endpoint_case, monkeypatch, tmp_path, change):
    from core import worker_exit
    from pathlib import Path

    marker = tmp_path / "exit.json"
    monkeypatch.setenv(worker_exit.EXIT_FILE_ENV, str(marker))
    worker = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(.2, .8, "می‌شود 中文")])
    tr.transcribe(worker)
    if change == "replaced":
        Path(worker.output_paths[0]).write_bytes(b"unrelated")
    from core import output_receipt
    run = worker.run_id if change != "other-run" else "1111111111111111"
    assert output_receipt.verified(marker, run) == (list(worker.output_paths) if change == "none" else [])


def test_found_file_is_named_even_when_history_is_unavailable(tmp_path, monkeypatch):
    source = tmp_path / "中文.wav"
    source.touch()
    task = _app_task(SimpleNamespace(audio=source), "0123456789abcdef")
    task.output_formats = ["srt"]
    task._pre_dispatch_outputs = ()
    path = source.with_suffix(".srt")
    path.write_text("می‌شود", encoding="utf-8")
    _kill(monkeypatch, task, history=None)
    assert task.status == "error" and not task.output_paths
    assert str(path) in task.error_reason
