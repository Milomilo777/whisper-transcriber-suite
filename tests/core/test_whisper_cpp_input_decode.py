"""Hermetic tests verifying WhisperCppBackend decodes audio in-process.

pywhispercpp 1.5.1 shells out to ``ffmpeg`` found via ``shutil.which`` for any
file that is not a 16 kHz 16-bit lowercase ``.wav`` and fails when ffmpeg is
not on PATH. The backend must decode via PyAV (``faster_whisper.audio``) into a
16 kHz mono float32 NumPy array and hand that array to ``Model.transcribe``.
"""
from __future__ import annotations

import shutil
import sys
import types
from typing import Any

import numpy as np
import pytest

from core.backends import whisper_cpp as wc


def _install_fake_decoder(monkeypatch: pytest.MonkeyPatch, fake_decode: Any) -> None:
    """Patch ``faster_whisper.audio.decode_audio`` without leaking stubs."""
    try:
        import faster_whisper.audio as fw_audio
    except ImportError:
        fake_audio = types.ModuleType("faster_whisper.audio")
        setattr(fake_audio, "decode_audio", fake_decode)
        if "faster_whisper" in sys.modules:
            monkeypatch.setattr(sys.modules["faster_whisper"], "audio", fake_audio, raising=False)
        else:
            fake_pkg = types.ModuleType("faster_whisper")
            setattr(fake_pkg, "audio", fake_audio)
            monkeypatch.setitem(sys.modules, "faster_whisper", fake_pkg)
        monkeypatch.setitem(sys.modules, "faster_whisper.audio", fake_audio)
    else:
        monkeypatch.setattr(fw_audio, "decode_audio", fake_decode)


class _FakeSegment:
    def __init__(self, t0: int, t1: int, text: str) -> None:
        self.t0 = t0
        self.t1 = t1
        self.text = text


class _StrictPyWhisperCppModel:
    """Rejects path strings without ffmpeg on PATH, like pywhispercpp 1.5.1."""

    detected_language = "en"

    def __init__(self) -> None:
        self.received: list[Any] = []
        self.kwargs: list[dict[str, Any]] = []

    def transcribe(self, media: Any, **kwargs: Any) -> list[_FakeSegment]:
        if isinstance(media, str):
            if shutil.which("ffmpeg") is None:
                raise RuntimeError("FFMPEG is not installed or not in PATH.")
        self.received.append(media)
        self.kwargs.append(kwargs)
        return [_FakeSegment(0, 150, " hello world ")]


@pytest.mark.parametrize("filename", ["clip.mp3", "clip.mp4", "clip.m4a", "44k.wav"])
def test_whisper_cpp_decodes_to_float32_array_without_ffmpeg_on_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path, filename: str,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setenv("PATH", "")

    samples = np.linspace(-0.5, 0.5, 1600, dtype=np.float32)
    decode_calls: list[tuple[str, int]] = []

    def fake_decode(path: str, sampling_rate: int = 16000) -> np.ndarray:
        decode_calls.append((path, sampling_rate))
        return samples

    _install_fake_decoder(monkeypatch, fake_decode)

    model = _StrictPyWhisperCppModel()
    backend = wc.WhisperCppBackend()
    backend._model = model
    backend._ready = True

    media_path = str(tmp_path / filename)
    segs, lang = backend.transcribe_to_segments(
        media_path, language="en", initial_prompt="names", duration=1.5,
    )

    assert decode_calls == [(media_path, 16000)]
    assert len(model.received) == 1
    passed = model.received[0]
    assert isinstance(passed, np.ndarray)
    assert passed.dtype == np.float32
    assert passed.ndim == 1
    assert np.array_equal(passed, samples)
    assert passed is samples  # decoded once, no extra copy
    assert model.kwargs == [{"language": "en", "initial_prompt": "names"}]
    assert len(segs) == 1
    assert segs[0]["start"] == 0.0
    assert segs[0]["end"] == 1.5
    assert segs[0]["text"] == "hello world"
    assert lang.language == "en"


def test_whisper_cpp_skips_decode_when_already_cancelled(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    decode_calls: list[str] = []
    _install_fake_decoder(monkeypatch, lambda path, sampling_rate=16000: decode_calls.append(path))

    model = _StrictPyWhisperCppModel()
    backend = wc.WhisperCppBackend()
    backend._model = model
    backend._ready = True

    logs: list[str] = []
    segs, lang = backend.transcribe_to_segments(
        str(tmp_path / "clip.mp3"),
        language="fr",
        log_cb=logs.append,
        cancelled=lambda: True,
    )

    assert decode_calls == []
    assert model.received == []
    assert segs == []
    assert lang.language == "fr"
    assert any("cancelled" in msg.lower() for msg in logs)


def test_whisper_cpp_skips_model_when_cancelled_during_decode(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    cancelled = {"flag": False}

    def fake_decode(path: str, sampling_rate: int = 16000) -> np.ndarray:
        cancelled["flag"] = True
        return np.zeros(800, dtype=np.float32)

    _install_fake_decoder(monkeypatch, fake_decode)

    model = _StrictPyWhisperCppModel()
    backend = wc.WhisperCppBackend()
    backend._model = model
    backend._ready = True

    segs, _ = backend.transcribe_to_segments(
        str(tmp_path / "clip.mp3"),
        cancelled=lambda: cancelled["flag"],
    )

    assert model.received == []
    assert segs == []
