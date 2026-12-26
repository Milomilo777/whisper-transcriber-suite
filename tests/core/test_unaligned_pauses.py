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


def _pair(first, second, end, following, gap_end=12.):
    chunks = [{"start": 0, "end": 32000},
              {"start": int(gap_end * 16000), "end": int((gap_end + 2) * 16000)}]
    raw = [fw.Segment(id=i, seek=0, start=a, end=b, text=text, tokens=[1], avg_logprob=-.1,
                      compression_ratio=1., no_speech_prob=0., words=None, temperature=0.)
           for i, (a, b, text) in enumerate([(0., end, first), (following, following + .8, second)])]
    with vad_window.clamp_vad_cue_bounds(40):
        return list(fw.restore_speech_timestamps(iter(raw), chunks, 16000))


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("first,second,end,following", [
    ("one two", "three", 4., 1.), ("one two", "three", 4., 2.),
    ("I will not", "Do not enter", 2.1, 2.1),
    ("اجازه نیست", "اینجا نیست", 2.1, 2.1),
])
def test_split_cannot_reorder_or_lose_words(endpoint_case, monkeypatch, resume, first, second, end, following):
    from copy import deepcopy
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 1)
    task = output_task(endpoint_case)
    draft = []
    task.cue_cb = lambda index, lines: draft.extend(lines)
    if resume:
        tr._write_periodic_checkpoint(task, [{"start": 0., "end": .6, "text": "saved"}], 1., "en", .99, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (1., ""))
    saved = []
    original = tr._write_periodic_checkpoint

    def record(task, segments, *args, **kwargs):
        saved.append(deepcopy(segments))
        return original(task, segments, *args, **kwargs)

    def collapse(task, rows, *args, **kwargs):
        rows[:] = tr._loop_guard.collapse_micro_cues(rows)
        return 0

    monkeypatch.setattr(tr, "_write_periodic_checkpoint", record)
    monkeypatch.setattr(tr, "_run_post_pipeline", collapse)
    install_model(monkeypatch, _pair(first, second, end, following, 40. if end == 4 else 12.),
                  duration=59. if resume else 60.)
    assert tr.resume_transcription(task) if resume else tr.transcribe(task) is None
    expected = (["saved"] if resume else []) + [first, second]
    assert [r["text"] for r in endpoint_case.writes[-1]] == expected
    assert [r[2] for r in draft] == expected
    assert saved and [r["text"] for r in saved[-1]] == expected
    for rows in saved + endpoint_case.writes:
        assert all(a["start"] < b["start"] for a, b in zip(rows, rows[1:]))


def test_actual_decoder_echo_still_collapses():
    echo = {"start": 12., "end": 12.1, "text": "not"}
    normal = {"start": 12.1, "end": 13.3, "text": "Do not enter"}
    assert tr._loop_guard.collapse_micro_cues([echo, normal]) == [normal]


def test_safe_following_cue_still_allows_split():
    first, second = _pair("one two", "three", 3., 3.)
    assert [r["text"] for r in vad_window.divide_at_pauses(first, tr._segment_to_dict(first, False))] == [
        "one", "two"]
    assert second.start == 13.


def test_lookahead_error_does_not_swallow_the_pending_cue():
    from types import SimpleNamespace
    cue = SimpleNamespace(start=0., end=14., words=None, text="one two")

    def fail():
        yield cue
        raise RuntimeError("decoder failed")

    it = vad_window._remember_pauses(fail(), [{"start": 0, "end": 2}, {"start": 12, "end": 14}], 1)
    assert next(it) is cue
    with pytest.raises(RuntimeError, match="decoder failed"):
        next(it)


@pytest.mark.parametrize("text,lang", [("東 京", "ja"), ("ภาษา ไทย", "th"), ("گفت‌وگو دوم", "fa"), ("東京", "ja")])
def test_explicit_space_survives_pause_json(text, lang):
    import json
    from core.server.httpd import openai_full_text
    from core.writers import json_writer

    seg = _decode(text)
    rows = vad_window.divide_at_pauses(seg, tr._segment_to_dict(seg, False))
    saved = json.loads(json_writer.write(rows))
    assert openai_full_text(saved, lang) == text
    assert len(saved) == 2
    assert saved[1].get("space_before", False) == (" " in text)


def test_real_resume_overlap_never_starts_inside_removed_silence(endpoint_case, monkeypatch):
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    task = output_task(endpoint_case)
    tr._write_periodic_checkpoint(task, [{"start": 0., "end": 1., "text": "one"}], 1., "en", .99, None)
    install_model(monkeypatch, [_decode("one two three")], duration=60.)
    assert tr.resume_transcription(task)
    rows = endpoint_case.writes[-1]
    assert " ".join(r["text"] for r in rows) == "one two three"
    assert [(r["start"], r["end"]) for r in rows] == [(0., 1.), (1., 2.), (40., 42.)]


def test_saved_cursor_in_silence_advances_to_next_speech():
    seg = _decode("one two three")
    result, = tr._resume_seam.new_lines([seg], "one", 3., lambda: pytest.fail("unexpected retry"))
    assert result.text.strip() == "two three"
    assert result.start == 40.


@pytest.mark.parametrize("first_end,expected", [(.3, 1), (.31, 2)])
def test_synthetic_microcue_threshold(first_end, expected):
    seg = _decode("one two", first_end=first_end, pad=0)
    assert len(vad_window.divide_at_pauses(seg, tr._segment_to_dict(seg, False))) == expected


@pytest.mark.parametrize("error", [KeyboardInterrupt, SystemExit])
def test_lookahead_shutdown_delivers_pending_cue_before_exit(error):
    from types import SimpleNamespace
    cue = SimpleNamespace(start=0., end=14., words=None, text="one two")

    def shutdown():
        yield cue
        raise error()

    it = vad_window._remember_pauses(shutdown(), [{"start": 0, "end": 2}, {"start": 12, "end": 14}], 1)
    try:
        pending = next(it)
    except (KeyboardInterrupt, SystemExit):
        pytest.fail("lost the last decoded cue on shutdown")
    assert pending is cue
    with pytest.raises(error):
        next(it)


def test_window_overrun_cannot_create_a_microduplicate():
    from types import SimpleNamespace
    from core.segment_ops import tidy_decoded_times
    first = SimpleNamespace(start=0., end=12.6, _decode_window_end=12.1, text="I will not", words=None)
    second = SimpleNamespace(start=12.1, end=13.3, text="Do not enter", words=None)
    chunks = [{"start": 0, "end": 2}, {"start": 12, "end": 14}]
    restored = vad_window._remember_pauses([first, second], chunks, 1)
    rows = [part for s in restored for part in vad_window.divide_at_pauses(s, tr._segment_to_dict(s, False))]
    final = tr._loop_guard.collapse_micro_cues(tidy_decoded_times(rows))
    assert [row["text"] for row in final] == ["I will not", "Do not enter"]
