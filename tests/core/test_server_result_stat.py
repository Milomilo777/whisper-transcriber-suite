"""A single inconclusive file check must not authorize deleting finished text."""

import os
from pathlib import Path

from core import history, transcriber
from core.server.jobs import JobManager


def test_result_survives_transient_stat_failure_during_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "absent.db")
    archive = tmp_path / "archive"
    content = b"Complete recording, only copy"
    failed = []
    real_isfile = os.path.isfile

    def write(task, *_):
        result = Path(task.file_path).with_suffix(".txt")
        result.write_bytes(content)
        written = transcriber._WrittenOutputs()
        written.append(str(result))
        written.by_format["txt"] = str(result)
        task.output_paths = written

    manager = JobManager(write, max_jobs=1, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(archive), record_history=False)
    jid = manager.submit_upload("talk.wav", b"audio", ["txt"])
    job = manager.get(jid)
    live = Path(job.work_dir) / "talk.txt"
    collect = manager._collect_outputs

    def collect_with_failed_check(job, task):
        # Windows may call a native isfile implementation without going through os.stat.
        def isfile(path):
            if not failed and isinstance(path, (str, os.PathLike)) and Path(path) == live:
                failed.append(live)
                return False
            return real_isfile(path)

        with monkeypatch.context() as patch:
            patch.setattr(os.path, "isfile", isfile)
            return collect(job, task)

    monkeypatch.setattr(manager, "_collect_outputs", collect_with_failed_check)
    manager._run_one(job)
    assert failed == [live] or ("txt", str(live)) in job.outputs
    assert job.outputs == [("txt", str(live))]
    assert (archive / jid[:12] / live.name).read_bytes() == content
    assert live.read_bytes() == content
    manager.submit_upload("next.wav", b"next", ["txt"])
    copies = (live, archive / jid[:12] / live.name)
    assert any(p.is_file() and p.read_bytes() == content for p in copies)
