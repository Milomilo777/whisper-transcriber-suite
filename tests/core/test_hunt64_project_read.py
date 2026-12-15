"""A transient project file read error must not change the next job."""

from pathlib import Path

from core import config, transcriber as tr
from core.server.jobs import Job, _ServerTask


def test_project_read_fails_once_then_next_server_job_uses_its_defaults(tmp_path, monkeypatch):
    def make_task(name):
        directory = tmp_path / name
        directory.mkdir()
        media = directory / "talk.wav"
        media.touch()
        return _ServerTask(Job(name, "upload", ["txt"], media_path=str(media), work_dir=str(directory)))

    first, second = make_task("a"), make_task("b")
    project = tmp_path / "a" / config.PROJECT_FILE_NAME
    project.write_text('{"vad_enabled": false}', encoding="utf-8")
    failed = False

    def open_project(path, *args, **kwargs):
        nonlocal failed
        if Path(path) == project and not failed:
            failed = True
            raise PermissionError("temporary sharing violation")
        return open(path, *args, **kwargs)

    monkeypatch.setattr(config, "open", open_project, raising=False)
    monkeypatch.setattr(tr, "config", {"vad_enabled": True})
    monkeypatch.setattr(tr, "load_config", lambda: {"vad_enabled": True})

    with tr._runtime_overrides_scope(first):
        assert tr._build_transcribe_kwargs(first)["vad_filter"] is True
    assert failed
    with tr._runtime_overrides_scope(second):
        assert tr._build_transcribe_kwargs(second)["vad_filter"] is True
    with tr._runtime_overrides_scope(first):
        assert tr._build_transcribe_kwargs(first)["vad_filter"] is False
    assert tr.config == {"vad_enabled": True}
