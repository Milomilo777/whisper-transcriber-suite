"""whisper.cpp keeps decode settings on the loaded model and defaults to English."""
from __future__ import annotations

from typing import Any

import pytest

from core.backends import whisper_cpp as wc


class _StickyModel:
    """The pinned pywhispercpp: English until told otherwise, and overrides stay."""

    def __init__(self) -> None:
        self.params: dict[str, Any] = {"language": "en", "initial_prompt": None}
        self.used: list[dict[str, Any]] = []

    def transcribe(self, media: Any, **overrides: Any) -> list[Any]:
        self.params.update(overrides)
        self.used.append(dict(self.params))
        return []


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setattr(wc, "_decode_audio", lambda path: [0.0])
    engine = wc.WhisperCppBackend()
    engine._model = _StickyModel()
    engine._ready = True
    return engine


def test_auto_language_is_detected_not_assumed_english(backend):
    backend.transcribe_to_segments("a.wav", language=None)
    assert backend._model.used[0]["language"] == ""  # whisper.cpp: detect


def test_one_job_does_not_leave_its_language_and_prompt_to_the_next(backend):
    backend.transcribe_to_segments("a.wav", language="fa", initial_prompt="names")
    backend.transcribe_to_segments("b.wav", language=None)
    second = backend._model.used[1]
    assert second["language"] == "" and not second["initial_prompt"]
