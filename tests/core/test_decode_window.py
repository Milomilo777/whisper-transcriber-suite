"""The decoding window follows the language, so that its text fits Whisper's 224 tokens per window."""
from __future__ import annotations

import dataclasses
import types

import pytest

import core.backends.faster_whisper_be as be
import core.transcriber as t


@dataclasses.dataclass
class _Info:
    language: str
    language_probability: float = 0.7
    all_language_probs: object = "probs"


@pytest.fixture
def model(monkeypatch):
    """A model that records the window of each call; ``detects`` is what it hears without a language."""
    calls: list[dict] = []

    def transcribe(self, audio, **options):
        window = options.get("chunk_length")
        if window is not None:
            self.feature_extractor.chunk_length = window  # as upstream does
        calls.append(options)
        given = options.get("language")
        return iter([types.SimpleNamespace(text="x")]), _Info(given or self.detects, 1.0 if given else 0.7)

    monkeypatch.setattr(be._WhisperModel, "transcribe", transcribe)
    made = object.__new__(be.WhisperModel)
    made.feature_extractor = types.SimpleNamespace(chunk_length=30)
    made.detects, made.calls = "en", calls
    return made


@pytest.mark.parametrize("language, window", [("te", 8), ("hi", 14), ("en", None), ("fa", None)])
def test_the_window_follows_the_given_language(model, language, window):
    model.transcribe("a.wav", language=language)
    assert [call["chunk_length"] for call in model.calls] == [window]
    # The previous text as a prompt makes a short window skip speech.
    assert model.calls[0].get("condition_on_previous_text") is (False if window else None)


def test_the_window_follows_the_detected_language(model):
    model.detects = "te"
    segments, info = model.transcribe("a.wav", language=None, beam_size=3)
    assert (info.language, info.language_probability, info.all_language_probs) == ("te", 0.7, "probs")
    assert [(c["language"], c.get("chunk_length"), c["beam_size"]) for c in model.calls] == [
        (None, None, 3), ("te", 8, 3)]
    assert [c.get("condition_on_previous_text") for c in model.calls] == [None, False]
    assert len(list(segments)) == 1


def test_another_language_is_decoded_once(model):
    _segments, info = model.transcribe("a.wav")
    assert info.language == "en" and len(model.calls) == 1


@pytest.mark.parametrize("options", [
    {"language": "te", "chunk_length": 15}, {"language": "te", "task": "translate"}, {"multilingual": True}])
def test_a_chosen_window_a_translation_and_mixed_speech_stay_as_they_are(model, options):
    model.detects = "te"
    model.transcribe("a.wav", **options)
    assert model.calls == [options]


def test_a_short_window_never_stays_in_the_shared_model(model):
    model.transcribe("a.wav", language="te")
    assert model.feature_extractor.chunk_length == 30


def test_the_batched_engine_uses_the_window_too(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(be._BatchedInferencePipeline, "transcribe",
                        lambda self, audio, **options: calls.append(options) or (iter(()), _Info("te")))
    object.__new__(be.BatchedInferencePipeline).transcribe("a.wav", batch_size=4)
    assert [(c.get("chunk_length"), c["batch_size"]) for c in calls] == [(None, 4), (8, 4)]


@pytest.mark.parametrize("pair, window", [(("te", "en"), 8), (("fa", "en"), 15)])
def test_mixed_speech_takes_the_shorter_window(monkeypatch, pair, window):
    monkeypatch.setattr(t, "mixed_language_pair", lambda task: pair)
    kwargs = t._build_transcribe_kwargs(t.TranscriptionTask("a.wav"))
    assert kwargs["multilingual"] and kwargs["chunk_length"] == window
