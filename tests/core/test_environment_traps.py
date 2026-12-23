"""Settings of the computer that must not break a job: another ffmpeg on PATH, a changed clock."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from core import optional_deps, separator, transcriber
from core.backends import cloud_stt


def test_demucs_finds_the_bundled_ffmpeg_before_another_one(tmp_path, monkeypatch):
    suffix = ".exe" if os.name == "nt" else ""
    for folder in ("ours", "theirs"):
        (tmp_path / folder).mkdir()
        for tool in ("ffmpeg", "ffprobe"):
            exe = tmp_path / folder / (tool + suffix)
            exe.write_bytes(b"")
            exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "theirs"))
    monkeypatch.setattr(separator, "bundled_binary", lambda name: str(tmp_path / "ours" / (name + suffix)))
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: seen.append(kwargs["env"]))
    separator._run_demucs_cli("a.mp4", tmp_path, model="m", log=None)
    for tool in ("ffmpeg", "ffprobe"):
        assert os.path.dirname(shutil.which(tool, path=seen[0]["PATH"]) or "") == str(tmp_path / "ours")
    assert str(tmp_path / "theirs") in seen[0]["PATH"].split(os.pathsep)


def test_demucs_keeps_path_without_a_bundled_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", "only-this")
    monkeypatch.setattr(separator, "bundled_binary", lambda name: name)
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: seen.append(kwargs["env"]))
    separator._run_demucs_cli("a.mp4", tmp_path, model="m", log=None)
    assert seen[0]["PATH"] == "only-this"


@pytest.fixture
def clock_jumps_ahead(monkeypatch):
    """Each look at the wall clock is a day later; the steady clock is untouched."""
    start, looks = time.time(), iter(range(10**9))
    monkeypatch.setattr(time, "time", lambda: start + 86400 * next(looks))


def test_a_clock_change_does_not_end_the_wait_for_google(monkeypatch, clock_jumps_ahead):
    states = iter([{"state": "PROCESSING"}, {"state": "ACTIVE"}])

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

    monkeypatch.setattr(cloud_stt.urllib.request, "urlopen", lambda *_a, **_k: Reply())
    monkeypatch.setattr(cloud_stt, "_json_body", lambda _r: next(states))
    monkeypatch.setattr(cloud_stt.time, "sleep", lambda _s: None)
    backend = SimpleNamespace(_api_key="k")
    cloud_stt.CloudSttBackend._wait_for_active(backend, "files/x")
    assert next(states, None) is None


def test_a_clock_change_does_not_end_the_wait_for_the_model(monkeypatch, clock_jumps_ahead):
    monkeypatch.setattr(transcriber, "MODEL_READY", False)
    monkeypatch.setattr(transcriber, "MODEL_ERROR", None)
    failure = threading.Timer(0.5, lambda: setattr(transcriber, "MODEL_ERROR", "reached"))
    failure.start()
    try:
        with pytest.raises(RuntimeError, match="reached"):
            transcriber.transcribe_chunk_to_text("a.wav", timeout_wait_model_s=60)
    finally:
        failure.cancel()


def test_the_package_install_limit_uses_the_steady_clock():
    import inspect

    source = inspect.getsource(optional_deps)
    assert "deadline = (time.monotonic() + timeout)" in source
