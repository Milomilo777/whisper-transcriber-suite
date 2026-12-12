"""Generated chapter titles should stay beside the archived transcript."""

import json
from pathlib import Path

from core import history, transcriber
from core.config import DEFAULT_CONFIG
from core.server.jobs import JobManager, STATUS_FINISHED


def test_eviction_keeps_generated_chapters_separate_from_json(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "absent.db")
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
                         outputs_root=str(archive), record_history=False)
    jid = manager.submit_upload("talk.wav", b"audio", ["json"],
                                options={"auto_chapters_enabled": True})
    job = manager.get(jid)
    manager._run_one(job)
    assert job.status == STATUS_FINISHED
    live = Path(manager.output_path(jid, "json"))
    assert job.outputs == [("json", str(live))]
    assert json.loads(live.read_bytes())[0]["text"] == "Hello"
    assert json.loads(live.with_suffix(".chapters.json").read_bytes()) == chapters
    saved = archive / jid[:12] / live.name
    assert json.loads(saved.with_suffix(".chapters.json").read_bytes()) == chapters

    manager.submit_upload("next.wav", b"next", ["json"])
    assert json.loads(saved.read_bytes())[0]["text"] == "Hello"
    assert json.loads(saved.with_suffix(".chapters.json").read_bytes()) == chapters
