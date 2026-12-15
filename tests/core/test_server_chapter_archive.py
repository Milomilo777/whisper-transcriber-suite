"""Generated chapter titles should stay beside the archived transcript."""

import json
from pathlib import Path

import pytest

from core import history, transcriber
from core.config import DEFAULT_CONFIG
from core.server import jobs
from core.server.jobs import JobManager, STATUS_FINISHED


@pytest.mark.parametrize("fail_chapter_copy", [False, True])
def test_eviction_keeps_generated_chapters_separate_from_json(tmp_path, monkeypatch, fail_chapter_copy):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(transcriber, "config", dict(DEFAULT_CONFIG))
    chapters = [{"start": 0, "end": 1, "title": "Introduction"}]

    def write(task, *_):
        task.output_paths = transcriber._write_outputs(
            str(Path(task.file_path).with_suffix("")),
            [{"start": 0, "end": 1, "text": "Hello"}],
            task.file_path, formats=task.output_formats,
            chapters=chapters, template="{base}.{ext}",
        )

    archive = tmp_path / "archive"
    manager = JobManager(write, max_jobs=1, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(archive), record_history=True)
    jid = manager.submit_upload("talk.wav", b"audio", ["json"],
                                options={"auto_chapters_enabled": True})
    job = manager.get(jid)
    copy = jobs._copy_output_atomic

    def interrupt_chapters(src, dest, **kwargs):
        if src.endswith(".chapters.json"):
            raise OSError("disk full")
        copy(src, dest, **kwargs)

    with monkeypatch.context() as fault:
        if fail_chapter_copy:
            fault.setattr(jobs, "_copy_output_atomic", interrupt_chapters)
        manager._run_one(job)
    assert job.status == STATUS_FINISHED
    live = Path(manager.output_path(jid, "json"))
    assert job.outputs == [("json", str(live))]
    assert json.loads(live.read_bytes())[0]["text"] == "Hello"
    assert json.loads(live.with_suffix(".chapters.json").read_bytes()) == chapters
    saved = archive / jid[:12] / live.name
    with history.HistoryDB() as db:
        row, = db.list_transcriptions()
    assert row["output_paths"] == [str(saved)]
    if fail_chapter_copy:
        assert "chapter" in job.warning.lower() and "Download" not in job.warning
        assert not saved.with_suffix(".chapters.json").exists()
    else:
        assert json.loads(saved.with_suffix(".chapters.json").read_bytes()) == chapters

    manager.submit_upload("next.wav", b"next", ["json"])
    assert json.loads(saved.read_bytes())[0]["text"] == "Hello"
    assert json.loads(saved.with_suffix(".chapters.json").read_bytes()) == chapters
