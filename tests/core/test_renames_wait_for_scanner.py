"""Finished work survives another program (a virus scanner) that holds a new file for a moment."""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
from pathlib import Path

import pytest

from core import llm, tts_kokoro, verified_download, voice_clone, yt_dlp_update
from core.backends import whisper_cpp
from core.server import jobs
from tests.core.test_tts_kokoro import _model_tarball, _Server, kokoro_cache  # noqa: F401

MODEL = b"verified contents!"


@pytest.fixture
def scanner(monkeypatch):
    """Refuse the first ``left`` renames, as Windows does while a file is open."""
    state = {"left": 2, "refused": 0}
    monkeypatch.setattr(verified_download.time, "sleep", lambda _s: None)

    def wrap(name):
        real = getattr(os, name)

        def move(src, dst, *args, **kwargs):
            if state["left"] > 0:
                state["left"] -= 1
                state["refused"] += 1
                raise PermissionError(13, "The process cannot access the file", str(src))
            return real(src, dst, *args, **kwargs)
        monkeypatch.setattr(os, name, move)

    wrap("replace")
    wrap("rename")
    return state


def _pin(monkeypatch, provider):
    requests = []

    class Response(io.BytesIO):
        headers = {"content-length": str(len(MODEL))}

        def getheader(self, name):
            return self.headers.get(name.lower())

    def urlopen(*_args, **_kwargs):
        requests.append(1)
        return Response(MODEL)

    monkeypatch.setattr(provider, "DEFAULT_MODEL_SIZE_BYTES", len(MODEL))
    monkeypatch.setattr(provider, "DEFAULT_MODEL_SHA256", hashlib.sha256(MODEL).hexdigest())
    monkeypatch.setattr(provider.offline, "require_online", lambda *_args: None)
    monkeypatch.setattr(provider.urllib.request, "urlopen", urlopen)
    return requests


@pytest.mark.parametrize("provider", [whisper_cpp, llm], ids=["cpp", "gguf"])
def test_model_download_waits_for_the_scanner(tmp_path, monkeypatch, scanner, provider):
    _pin(monkeypatch, provider)
    dest = tmp_path / "model.bin"
    assert provider.download_default_model(dest=dest) == str(dest)
    assert dest.read_bytes() == MODEL
    assert scanner["refused"] == 2


@pytest.mark.parametrize("provider", [whisper_cpp, llm], ids=["cpp", "gguf"])
def test_verified_model_that_stays_locked_is_kept_and_installed_next_time(
        tmp_path, monkeypatch, scanner, provider):
    requests = _pin(monkeypatch, provider)
    dest = tmp_path / "model.bin"
    scanner["left"] = 1000
    with pytest.raises(PermissionError):
        provider.download_default_model(dest=dest)
    kept, = tmp_path.glob("*.part")
    assert kept.read_bytes() == MODEL
    with pytest.raises(PermissionError):  # still held: neither deleted nor fetched again
        provider.download_default_model(dest=dest)
    assert kept.read_bytes() == MODEL
    scanner["left"] = 0

    def offline_now(*_args):
        raise AssertionError("the finished download needs no network")

    monkeypatch.setattr(provider.offline, "require_online", offline_now)
    assert provider.download_default_model(dest=dest) == str(dest)
    assert dest.read_bytes() == MODEL
    assert not list(tmp_path.glob("*.part"))
    assert requests == [1]


@pytest.mark.parametrize("provider,name", [
    (whisper_cpp, ".whisper-cpp-abc.part"), (llm, "model.bin.1-0123abcd.part")], ids=["cpp", "gguf"])
def test_a_wrong_leftover_is_never_installed(tmp_path, monkeypatch, provider, name):
    requests = _pin(monkeypatch, provider)
    (tmp_path / name).write_bytes(b"x" * len(MODEL))
    dest = tmp_path / "model.bin"
    provider.download_default_model(dest=dest)
    assert dest.read_bytes() == MODEL
    assert requests == [1]


def test_kokoro_voice_folder_waits_for_the_scanner(kokoro_cache, scanner):  # noqa: F811
    _folder, install = kokoro_cache
    install(_Server(_model_tarball()))
    target = tts_kokoro.download()
    assert (target / "model.onnx").is_file()
    assert scanner["refused"] == 2


@pytest.mark.parametrize("exclusive", [False, True])
def test_server_output_waits_for_the_scanner(tmp_path, scanner, exclusive):
    if exclusive and os.name != "nt":
        pytest.skip("POSIX publishes a new name with a link, not a rename")
    source = tmp_path / "a.srt"
    source.write_text("text", encoding="utf-8")
    dest = tmp_path / "out.srt"
    jobs._copy_output_atomic(str(source), str(dest), exclusive=exclusive)
    assert dest.read_text(encoding="utf-8") == "text"
    assert not list(tmp_path.glob(".server-output-*"))
    assert scanner["refused"] == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows refuses an existing name")
def test_server_output_never_replaces_an_existing_name(tmp_path):
    source = tmp_path / "a.srt"
    source.write_text("new", encoding="utf-8")
    dest = tmp_path / "out.srt"
    dest.write_text("theirs", encoding="utf-8")
    with pytest.raises(FileExistsError):
        jobs._copy_output_atomic(str(source), str(dest), exclusive=True)
    assert dest.read_text(encoding="utf-8") == "theirs"


def test_trimmed_reference_and_yt_dlp_copy_wait_for_the_scanner(tmp_path, monkeypatch, scanner):
    def ffmpeg(cmd, **_kwargs):
        Path(cmd[-1]).write_bytes(b"RIFF")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", ffmpeg)
    out = tmp_path / "ref.wav"
    voice_clone.trim_reference_sample("in.mp3", str(out), 5)
    assert out.read_bytes() == b"RIFF"
    assert scanner["refused"] == 2

    monkeypatch.setattr(yt_dlp_update, "_forget_cached_record", lambda: None)
    scanner["left"] = 2
    bundled = tmp_path / "yt-dlp"
    bundled.write_bytes(b"program")
    yt_dlp_update._seed(str(bundled), tmp_path / "cache" / "yt-dlp")
    assert (tmp_path / "cache" / "yt-dlp").read_bytes() == b"program"
    assert scanner["refused"] == 4
