"""An option from one project must not persist after a transient open error."""

from pathlib import Path

from core import config
from core.server.jobs import Job, JobManager, _ServerTask


def test_project_sharing_error_cannot_disable_vad_for_another_job(tmp_path, monkeypatch):
    from core import transcriber

    settings = dict(config.DEFAULT_CONFIG, vad_enabled=True)
    monkeypatch.setattr(transcriber, "config", settings.copy())
    monkeypatch.setattr(transcriber, "load_config", settings.copy)
    # Stop the optionless job's parent search inside this temporary tree.
    (tmp_path / config.PROJECT_FILE_NAME).write_text("{}", encoding="utf-8")

    def server_task(name, **options):
        directory = tmp_path / name
        directory.mkdir()
        path = directory / "audio.wav"
        path.touch()
        job = Job(name, "upload", ["txt"], work_dir=str(directory), media_path=str(path), options=options)
        JobManager._write_override_file(object.__new__(JobManager), job)
        return _ServerTask(job)

    first = server_task("first", vad_enabled=False)
    first.server_overrides = None
    second = server_task("second")
    project = tmp_path / "first" / config.PROJECT_FILE_NAME
    busy = True

    def open_once_busy(path, *args, **kwargs):
        nonlocal busy
        if busy and Path(path) == project:
            busy = False
            raise PermissionError("file busy")
        return open(path, *args, **kwargs)

    monkeypatch.setattr(config, "open", open_once_busy, raising=False)
    with transcriber._runtime_overrides_scope(first):
        pass
    assert not busy
    with transcriber._runtime_overrides_scope(second):
        assert transcriber._build_transcribe_kwargs(second)["vad_filter"] is True
