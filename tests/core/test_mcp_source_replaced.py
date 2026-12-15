"""Exporting a staged local job must account for a different take at its path."""

from pathlib import Path

import pytest

from core.server import jobs


@pytest.mark.parametrize("replacement", [b"completely different recording", b"other"])
def test_local_export_detects_new_take_at_old_path(tmp_path, monkeypatch, replacement):
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    source = recordings / "take.wav"
    source.write_bytes(b"first")
    monkeypatch.setattr(jobs, "require_staging_space", lambda *args: None)

    def write(task, *_):
        staged = Path(task.file_path)
        assert staged.read_bytes() == b"first"
        result = staged.with_suffix(".txt")
        result.write_bytes(b"first take")
        task.output_paths = [str(result)]

    manager = jobs.JobManager(write, jobs_root=str(tmp_path / "jobs"), record_history=False)
    jid = manager.submit_local(str(source), str(recordings), ["txt"])
    job = manager.get(jid)
    source.rename(recordings / "original.wav")
    source.write_bytes(replacement)
    manager._run_one(job)

    assert source.read_bytes() == replacement
    assert Path(manager.output_path(jid, "txt")).read_bytes() == b"first take"
    exports = list(recordings.glob("take.*.txt"))
    assert not exports
    assert job.warning and job.status == "error"
    assert job.export_failed_after_completion
