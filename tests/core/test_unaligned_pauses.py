"""The time a cue leaves the screen can be known even without word times."""
from __future__ import annotations

import pytest
import faster_whisper.transcribe as fw

from core import _checkpoint as cp, transcriber as tr, vad_window
from tests.core.test_transcription_endpoint_bounds import endpoint_case, install_model, output_task  # noqa: F401


def _decode(text, *, first_end=2., next_start=40., third=None, words=None, pad=400):
    chunks = [{"start": round(16000 * a), "end": round(16000 * b)}
              for a, b in [(0., first_end), (next_start, next_start + 2.)]]
    if third:
        chunks.append({"start": 16000 * third, "end": 16000 * (third + 2)})
    raw = fw.Segment(id=1, seek=0, start=0., end=first_end + 2. * (len(chunks) - 1),
                     text=text, tokens=[1], avg_logprob=-.1, compression_ratio=1.,
                     no_speech_prob=0., words=words, temperature=0.)
    with vad_window.clamp_vad_cue_bounds(pad):
        restored = fw.restore_speech_timestamps(iter([raw]), chunks, 16000)
    cue, = restored
    return cue


@pytest.mark.parametrize("mode", ["whole", "range", "resume"])
def test_measured_pause_reaches_files_without_word_times(endpoint_case, monkeypatch, mode):
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    task = output_task(endpoint_case)
    expected = [("گفت‌وگو", 0., 2.), ("بعدش", 40., 42.)]
    if mode == "resume":
        tr._write_periodic_checkpoint(task, [{"start": 0., "end": .6, "text": "saved"}], 1., "en", .99, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (1., ""))
    if mode == "range":
        task.clip_start = 1.
        task.clip_end = 60.
    if mode != "whole":
        expected = [(t, a + 1., b + 1.) for t, a, b in expected]
    if mode == "resume":
        expected.insert(0, ("saved", 0., .6))
    install_model(monkeypatch, [_decode(" گفت‌وگو بعدش")], duration=60. if mode == "whole" else 59.)
    assert tr.resume_transcription(task) if mode == "resume" else tr.transcribe(task) is None
    rows = endpoint_case.writes[-1]
    assert [(r["text"], r["start"], r["end"]) for r in rows] == expected
    assert not any(r.get("words") for r in rows)


@pytest.mark.parametrize("text,options,parts", [
    ("قبل بعد", {"pad": 0}, ["قبل", "بعد"]),
    ("one.example", {}, ["one.example"]),
    ("one  two", {}, ["one  two"]),
    ("hi there", {"next_start": 7.}, ["hi", "there"]),
    ("hi there", {"next_start": 6.99}, ["hi there"]),
    ("گفت‌وگو", {}, ["گفت‌وگو"]),
    ("3.14159", {}, ["3.14159"]),
    ("hello ?", {}, ["hello ?"]),
    ("你好朋友", {}, ["你好", "朋友"]),
    ("one two six", {"third": 55}, ["one", "two", "six"]),
    ("one two", {"words": [fw.Word(.1, .9, " one", .9), fw.Word(3., 3.5, " two", .9)]}, ["one two"]),
])
def test_only_known_removed_pauses_and_safe_text_edges(text, options, parts):
    seg = _decode(text, **options)
    row = tr._segment_to_dict(seg, True)
    pieces = vad_window.divide_at_pauses(seg, row)
    assert [p["text"] for p in pieces] == parts
    assert all(a["end"] + 5 <= b["start"] for a, b in zip(pieces, pieces[1:]))
    assert row["text"] == text
