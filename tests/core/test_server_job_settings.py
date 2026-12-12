"""A phone or assistant job must keep its options across temporary disk errors."""
from pathlib import Path

import pytest


@pytest.mark.parametrize("failure", ["write", "first_read", "second_read"])
def test_job_options_apply_and_do_not_leak_after_sidecar_error(tmp_path, monkeypatch, failure):
    from core import config, transcriber
    from core.server import jobs

    monkeypatch.setattr(transcriber, "load_config", lambda: {})
    monkeypatch.setattr(transcriber, "config", {"vad_enabled": True, "batch_size": 16})
    # A file higher in the cache tree must not replace a failed job file.
    (tmp_path / config.PROJECT_FILE_NAME).write_text('{"batch_size": 32}', encoding="utf-8")
    read = config.load_project_overrides
    reads = []

    def flaky_read(path):
        reads.append(path)
        if (failure, len(reads)) in {("first_read", 1), ("second_read", 2)}:
            return {}  # load_project_overrides handles an OSError this way
        return read(path)

    def flaky_open(path, mode="r", *args, **kwargs):
        if failure == "write" and Path(path).name == config.PROJECT_FILE_NAME and mode == "w":
            raise PermissionError("settings file in use")
        return open(path, mode, *args, **kwargs)

    monkeypatch.setattr(config, "load_project_overrides", flaky_read)
    monkeypatch.setattr(jobs, "open", flaky_open, raising=False)
    observed = []

    def record(task, *_args):
        with transcriber._runtime_overrides_scope(task):
            observed.append((transcriber.config["vad_enabled"], transcriber.config["batch_size"]))
            path = Path(task.file_path).with_suffix(".txt")
            path.write_text("meeting", encoding="utf-8")
            task.output_paths = [str(path)]

    manager = jobs.JobManager(record, jobs_root=str(tmp_path / "jobs"), record_history=False)
    try:
        jid = manager.submit_upload("meeting.wav", b"audio", ["txt"],
                                    options={"vad_enabled": False, "batch_size": 4})
        job = manager.get(jid)
        manager._run_one(job)
        assert job.status == jobs.STATUS_FINISHED
        assert observed == [(False, 4)]
        assert transcriber.config == {"vad_enabled": True, "batch_size": 16}
        assert Path(manager.output_path(jid, "txt")).read_text(encoding="utf-8") == "meeting"
    finally:
        manager.stop()


def test_in_memory_server_settings_still_use_project_validation(monkeypatch, tmp_path):
    from core import transcriber
    from core.server.jobs import Job, _ServerTask

    monkeypatch.setattr(transcriber, "load_config", lambda: {})
    monkeypatch.setattr(transcriber, "config", {"batch_size": 8, "device": "cpu"})
    job = Job("example", "upload", ["txt"], media_path=str(tmp_path / "clip.wav"),
              options={"batch_size": 9999, "device": "cuda", "vad_enabled": False})
    with transcriber._runtime_overrides_scope(_ServerTask(job)):
        assert transcriber.config["batch_size"] == 8
        assert transcriber.config["device"] == "cpu"
        assert transcriber.config["vad_enabled"] is False
    assert "vad_enabled" not in transcriber.config
