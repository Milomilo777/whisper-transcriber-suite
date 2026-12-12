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
