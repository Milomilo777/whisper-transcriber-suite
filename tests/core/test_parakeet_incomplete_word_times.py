"""The ASR text is still available when the final word lacks an end time."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from core import transcriber
from core.backends import nvidia_asr
from core.convert import parse_to_segments
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task


def test_a_contraction_split_between_records_keeps_its_clocks():
    result = {"text": "I can't hear", "chunks": [
        {"text": word, "timestamp": (i, i + 1)}
        for i, word in enumerate(["I", "can", "'t", "hear"])]}
    assert len(nvidia_asr._word_segments(result, 4)[0]["words"]) == 4


def test_missing_word_record_keeps_the_complete_parakeet_sentence():
    chunks = [{"text": " Do", "timestamp": (0, .3)},
              {"text": " proceed", "timestamp": (.8, 1.5)}]
    result = {"text": "Do not proceed", "chunks": chunks}
    assert nvidia_asr._word_segments(result, 2) == [
        {"start": 0, "end": 2, "text": "Do not proceed", "words": []}]
    chunks.insert(1, {"text": " not", "timestamp": (.3, .7)})
    assert len(nvidia_asr._word_segments(result, 2)[0]["words"]) == 3
    # A shorter summary is no reason to discard words the model did time.
    result["text"] = "Do proceed"
    assert nvidia_asr._word_segments(result, 2)[0]["text"] == "Do not proceed"


@pytest.mark.parametrize("timed_prefix", [True, False])
def test_unfinished_word_clock_does_not_erase_decoded_text(endpoint_case, monkeypatch, timed_prefix):
    chunks = [{"text": " Do", "timestamp": (0.0, 0.4)}] if timed_prefix else []
    chunks.append({"text": " not", "timestamp": (0.4 if timed_prefix else 0.0, None)})
    text = "Do not" if timed_prefix else "not"
    backend = nvidia_asr.NvidiaAsrBackend()
    backend._ready = True
    backend._device = "cpu"

    # The word clocks start at zero again in the second window.
    def decode_window(path, start, end):
        return np.full(round((end - start) * nvidia_asr.TARGET_SR), start, dtype=np.float32)

    def pipeline(inputs, **kwargs):
        if not np.any(inputs["raw"]):
            return {"text": "", "chunks": []}
        return {"text": text, "chunks": chunks}

    backend._pipe = pipeline
    monkeypatch.setattr(nvidia_asr, "plan_chunks", lambda duration, size: [(0, 1), (1, duration)])
    monkeypatch.setattr(nvidia_asr, "_decode_window", decode_window)
    task = output_task(endpoint_case)
    transcriber._transcribe_via_alt_backend("nvidia_asr", task, None, None, None, backend=backend)
    subtitle = next(Path(p) for p in task.output_paths if p.endswith(".srt"))
    cues = parse_to_segments(str(subtitle))
    assert " ".join(cue["text"] for cue in cues) == text
    assert all(1.0 <= cue["start"] < cue["end"] <= endpoint_case.duration for cue in cues)


@pytest.mark.parametrize("stamp", [(None, 0.8), (0.5, None), (0.5,), (0.5, float("nan")), (0.7, 0.6)])
def test_only_affected_piece_loses_word_timing(monkeypatch, caplog, stamp):
    backend = nvidia_asr.NvidiaAsrBackend()
    backend._ready = True
    backend._device = "cpu"
    backend._cuda_max_samples = nvidia_asr.TARGET_SR
    results = iter([
        {"text": "", "chunks": []},
        {"chunks": [{"text": "Do", "timestamp": (0, 0.4)}, {"text": " not", "timestamp": stamp}]},
        {"text": "stop", "chunks": [{"text": " stop", "timestamp": (0.1, 0.5)}]},
    ])
    backend._pipe = lambda *a, **kw: next(results)
    monkeypatch.setattr(nvidia_asr, "plan_chunks", lambda *args: [(0, 3)])
    monkeypatch.setattr(nvidia_asr, "_decode_window", lambda *args: np.zeros(3 * nvidia_asr.TARGET_SR))
    segments, _ = backend.transcribe_to_segments("clip.wav", duration=3)
    assert [(s["start"], s["end"], s["text"]) for s in segments] == [
        (1.0, 2.0, "Do not"), (2.1, 2.5, "stop"),
    ]
    assert not segments[0]["words"] and segments[1]["words"][0]["start"] == 2.1
    assert "incomplete word timings" in caplog.text


@pytest.mark.parametrize("chunks", [
    [{"text": " Do", "timestamp": (0, .4)}],
    [{"text": " Do", "timestamp": (0, .4)}, {"text": "", "timestamp": (.4, .6)}],
    [{"text": " Do", "timestamp": (0, .4)}, {"text": " not", "timestamp": (1.2, 1.5)}],
    [{"text": " Do", "timestamp": (.5, .8)}, {"text": " not", "timestamp": (0, .3)}],
])
def test_incomplete_word_coverage_keeps_the_decoded_piece(chunks):
    piece = nvidia_asr._word_segments({"text": "Do not", "chunks": chunks}, 1.0)
    assert piece == [{"text": "Do not", "start": 0.0, "end": 1.0, "words": []}]


@pytest.mark.parametrize("last_end", [None, .8])
def test_longer_chunk_transcript_keeps_its_last_word(last_end):
    result = {"text": "Do", "chunks": [
        {"text": " Do", "timestamp": (0, .4)}, {"text": " not", "timestamp": (.4, last_end)},
    ]}
    piece = nvidia_asr._word_segments(result, 1.0)
    assert [s["text"] for s in piece] == ["Do not"]
    assert bool(piece[0]["words"]) == (last_end is not None)


def test_whitespace_differences_retain_word_times():
    result = {"text": " Do   not ", "chunks": [
        {"text": " Do", "timestamp": (0, .4)}, {"text": " not", "timestamp": (.4, .8)},
    ]}
    piece = nvidia_asr._word_segments(result, 1.0)
    assert [w["word"] for w in piece[0]["words"]] == ["Do", "not"]


@pytest.mark.parametrize("plain", ["Do stop", "Do.", "not stop!", "Do not stop."])
def test_plain_text_cannot_shorten_a_matching_timed_phrase(plain):
    result = {"text": plain, "chunks": [
        {"text": " Do", "timestamp": (0, .3)},
        {"text": " not", "timestamp": (.3, .5)},
        {"text": " stop", "timestamp": (.5, .9)},
    ]}
    piece = nvidia_asr._word_segments(result, 1.)
    assert [w["word"] for w in piece[0]["words"]] == ["Do", "not", "stop"]


def test_distinct_numeric_sign_is_not_a_missing_word():
    result = {"text": "minus -5", "chunks": [
        {"text": "minus", "timestamp": (0, .3)},
        {"text": "only", "timestamp": (.3, .5)},
        {"text": "5", "timestamp": (.5, .9)},
    ]}
    assert nvidia_asr._word_segments(result, 1.)[0]["text"] == "minus -5"


@pytest.mark.parametrize("plain", ["Good bye", "GOODBYE!", "Goodbye, friend."])
def test_summary_formatting_does_not_drop_timed_speech(plain):
    result = {"text": plain, "chunks": [
        {"text": "goodbye", "timestamp": (0, .4)},
        {"text": "friend", "timestamp": (.4, .9)},
    ]}
    piece = nvidia_asr._word_segments(result, 1.)
    assert [w["word"] for w in piece[0]["words"]] == ["goodbye", "friend"]


def test_short_word_outweighs_missing_sentence_punctuation_on_bad_clock():
    result = {"text": "Go!", "chunks": [
        {"text": "Go", "timestamp": (0, .4)},
        {"text": "I", "timestamp": (.4, None)},
    ]}
    assert nvidia_asr._word_segments(result, 1.) == [
        {"start": 0., "end": 1., "text": "Go I", "words": []}]


def test_decimal_point_cannot_be_treated_as_a_sentence_ending():
    result = {"text": "1.5", "chunks": [
        {"text": "1.", "timestamp": (0, .4)},
        {"text": "5", "timestamp": (.4, .9)},
    ]}
    assert len(nvidia_asr._word_segments(result, 1.)[0]["words"]) == 2


@pytest.mark.parametrize("end", [.9, None])
def test_punctuation_before_a_number_does_not_erase_timed_speech(end):
    result = {"text": "Version, 2", "chunks": [
        {"text": "version", "timestamp": (0, .3)},
        {"text": "2", "timestamp": (.3, .6)},
        {"text": "released", "timestamp": (.6, end)},
    ]}
    assert nvidia_asr._word_segments(result, 1.)[0]["text"] == "version 2 released"


@pytest.mark.parametrize(("summary", "words"), [
    ("Don\u2019t", ["don't", "go"]),
    ("1.5", ["1", ".", "5"]),
])
def test_apostrophe_and_decimal_chunk_boundaries_keep_the_words(summary, words):
    result = {"text": summary, "chunks": [
        {"text": word, "timestamp": (i, i + 1)} for i, word in enumerate(words)
    ]}
    piece = nvidia_asr._word_segments(result, len(words))
    assert [w["word"] for w in piece[0]["words"]] == words
