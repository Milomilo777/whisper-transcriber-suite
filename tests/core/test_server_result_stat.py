"""A single inconclusive file check must not authorize deleting finished text."""

import os
from pathlib import Path

import pytest

from core import history, transcriber
from core.server import jobs
from core.server.jobs import JobManager


@pytest.mark.parametrize("failure", [None, PermissionError, FileNotFoundError])
def test_result_survives_transient_stat_failure_during_collection(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "absent.db")
    archive = tmp_path / "archive"
    content = b"Complete recording, only copy"
    failed = []
    real_isfile = os.path.isfile
    real_stat = os.stat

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

        def stat(path, *args, **kwargs):
            if not failed and isinstance(path, (str, os.PathLike)) and Path(path) == live:
                failed.append(live)
                raise failure("temporarily unavailable")
            return real_stat(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            if failure is None:
                patch.setattr(os.path, "isfile", isfile)
            else:
                patch.setattr(os, "stat", stat)
            return collect(job, task)

    monkeypatch.setattr(manager, "_collect_outputs", collect_with_failed_check)
    manager._run_one(job)
    assert failed == [live] or ("txt", str(live)) in job.outputs
    if failure is not None:
        assert failed == [live]
    assert job.outputs == [("txt", str(live))]
    assert (archive / jid[:12] / live.name).read_bytes() == content
    assert live.read_bytes() == content
    manager.submit_upload("next.wav", b"next", ["txt"])
    copies = (live, archive / jid[:12] / live.name)
    assert any(p.is_file() and p.read_bytes() == content for p in copies)


def test_temporarily_missing_result_leaves_a_recovery_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "absent.db")

    def write(task, *_):
        result = Path(task.file_path).with_suffix(".txt")
        result.write_bytes(b"only copy")
        written = transcriber._WrittenOutputs()
        written.append(str(result))
        written.by_format["txt"] = str(result)
        task.output_paths = written

    archive = tmp_path / "archive"
    manager = JobManager(write, max_jobs=1, jobs_root=str(tmp_path / "jobs"),
                         outputs_root=str(archive), record_history=False)
    jid = manager.submit_upload("talk.wav", b"audio", ["txt"])
    job = manager.get(jid)
    with monkeypatch.context() as fault:
        fault.setattr(jobs, "_reported_file", lambda path: False)
        manager._run_one(job)
    assert not job.outputs and job.warning
    receipt = jobs._read_keep_record(os.path.join(job.work_dir, jobs._KEEP_FILE))
    assert receipt == (["talk.txt"], True)
    manager.submit_upload("next.wav", b"next", ["txt"])
    assert (archive / jid[:12] / "talk.txt").read_bytes() == b"only copy"
