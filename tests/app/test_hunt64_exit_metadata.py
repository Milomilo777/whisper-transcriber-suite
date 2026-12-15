"""The last poll may be earlier than both detection and completion."""
from pathlib import Path

from tests.app.test_exit_settles_finished_jobs import _done, _exit, _row, _setup, _write


def test_exit_reads_queued_language_before_done(tmp_path):
    service, app, db, rid, task = _setup(tmp_path, language="")
    try:
        task.output_formats = ["srt"]
        app.worker_events.put({
            "event": "language_detected", "_worker_id": 1, "file_path": task.file_path,
            "language": "es", "probability": 0.99,
        })
        app.worker_events.put(_done(task, [_write(tmp_path / "talk.srt")]))
        app.worker_events.put(_exit())

        assert service.settle_done_on_exit() == 1
        assert _row(db, rid)["language"] == "es"
    finally:
        db.close()


def test_exit_keeps_worker_selected_audio_track_for_empty_json(tmp_path):
    service, app, db, rid, task = _setup(tmp_path, language="")
    try:
        _write(Path(task.file_path), "media")
        task.output_formats = ["json"]
        output = _write(tmp_path / "talk.json", "[]")
        app.worker_events.put(_done(task, [output], no_speech=True, word_count=0, audio_track=1))
        app.worker_events.put(_exit())

        assert service.settle_done_on_exit() == 1
        assert _row(db, rid)["status"] == "finished"
        assert db.audio_track_for_transcript(task.file_path, output) == 1
        assert _row(db, rid)["run_options"]["audio_track"] == 1
    finally:
        db.close()
