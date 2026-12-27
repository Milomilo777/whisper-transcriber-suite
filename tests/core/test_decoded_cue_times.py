"""Decoded cues leave the screen when the speech stops, and no word is lost for it."""
from __future__ import annotations

import copy

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.segment_ops import LONG_PAUSE_S, tidy_decoded_times
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, Word, endpoint_case, install_model, output_task,
)


def _cue(text: str, *times: tuple[float, float], words: list[str] | None = None, **extra) -> dict:
    words = text.split() if words is None else words
    return {"start": times[0][0], "end": times[-1][1], "text": text, **extra,
            "words": [{"start": a, "end": b, "word": w} for w, (a, b) in zip(words, times, strict=True)]}


def _shape(cues: list[dict]) -> list[tuple]:
    return [(c["text"], c["start"], c["end"]) for c in cues]


def test_a_line_is_divided_at_a_long_pause():
    cue = _cue("He gave up, and walked away.", (1, 1.2), (1.2, 1.5), (1.5, 2), (40, 40.2), (40.2, 40.6), (40.6, 41),
               suspect=True)
    before = copy.deepcopy(cue)
    left, right = tidy_decoded_times([cue])
    assert _shape([left, right]) == [("He gave up,", 1, 2), ("and walked away.", 40, 41)]
    assert left["words"] + right["words"] == before["words"] and left["suspect"] and right["suspect"]
    assert cue == before


@pytest.mark.parametrize("text, words", [
    ("彼は帰りました。そして寝た。", ["彼は", "帰りました。", "そして", "寝た。"]),
    ("به خانه رفت و خوابید.", ["به", "خانه", "رفت و", "خوابید."]),
    ("l'une, vous plairait-il ?", ["l", "'une,", "vous", "plairait-il ?"]),
])
def test_every_script_is_divided_between_its_words(text, words):
    cues = tidy_decoded_times([_cue(text, (0, 1), (1, 2), (20, 21), (21, 22), words=words)])
    assert [(c["start"], c["end"]) for c in cues] == [(0, 2), (20, 22)]
    assert "".join("".join(c["text"].split()) for c in cues) == "".join(text.split())


def test_two_pauses_give_three_lines():
    cues = tidy_decoded_times([_cue("one two three", (0, 1), (10, 11), (30, 31))])
    assert _shape(cues) == [("one", 0, 1), ("two", 10, 11), ("three", 30, 31)]


def test_a_word_without_a_length_is_divided_too():
    left, right = tidy_decoded_times([_cue("So he left", (1, 1), (40, 40.5), (40.5, 41))])
    assert _shape([left, right]) == [("So", 1, 1.5), ("he left", 40, 41)]
    assert left["words"] == [{"start": 1, "end": 1.5, "word": "So"}]
    left, right = tidy_decoded_times([_cue("he left", (1, 1.5), (40, 40))])
    assert _shape([left, right]) == [("he", 1, 1.5), ("left", 39.5, 40)]
    middle = tidy_decoded_times([_cue("one two three", (0, 1), (30, 30), (60, 61))])
    assert _shape(middle) == [("one", 0, 1), ("two", 30, 30.5), ("three", 60, 61)]


def test_a_mark_alone_stays_with_its_words():
    late, = tidy_decoded_times([_cue("Come here ? »", (0, 1), (1, 2), (2, 2.1), (40, 40))])
    assert (late["text"], late["start"], late["end"]) == ("Come here ? »", 0, 2.1)
    early, = tidy_decoded_times([_cue("« Come here", (0, 0), (40, 41), (41, 42))])
    assert (early["text"], early["start"], early["end"]) == ("« Come here", 40, 42)
    assert all(40 <= w["start"] <= w["end"] for w in early["words"])


@pytest.mark.parametrize("cue", [
    _cue("a slow speaker", (0, 1), (1 + LONG_PAUSE_S - .1, 7), (7, 8)),
    {"start": 0, "end": 50, "text": "no word times"}, {"start": 0, "end": 50, "text": "none", "words": []},
    _cue("these are other words", (0, 1), (40, 41), words=["not", "them"]),
])
def test_a_line_without_a_known_long_pause_stays_whole(cue):
    assert tidy_decoded_times([cue]) == [cue]


def test_a_line_ends_when_the_next_one_begins():
    cues = [_cue("one two", (0, 1), (1, 2.2)), {"start": 2, "end": 3, "text": "three"},
            {"start": 3, "end": 14, "text": "a guessed end"}, {"start": 4, "end": 5, "text": "four"}]
    tidy = tidy_decoded_times(cues)
    assert [(c["start"], c["end"]) for c in tidy] == [(0, 2), (2, 3), (3, 4), (4, 5)]
    assert [(w["start"], w["end"]) for w in tidy[0]["words"]] == [(0, 1), (1, 2)]


@pytest.mark.parametrize("cues", [
    [{"start": 5, "end": 9, "text": "one"}, {"start": 5, "end": 6, "text": "two"}],
    [{"start": 5, "end": 9, "text": "one"}, {"start": 4, "end": 6, "text": "two"}],
    [{"start": 0.0, "end": 9.0, "text": "a b", "words": [
        {"start": 0.0, "end": 1.5, "word": "a"}, {"start": 10 ** 400, "end": 10 ** 400, "word": "b"}]}],
    ["junk"], [{"text": "no times"}, {"text": "at all"}], [{"start": 1, "end": 2, "text": "a", "words": [{}, {}]}],
])
def test_lines_that_cannot_be_put_in_order_stay_as_they_are(cues):
    assert tidy_decoded_times(cues) == cues


def test_text_words_and_order_survive_any_times():
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies
    word = st.sampled_from(["one", "two,", "سه", "چهار؟", "五", "छह", "«", "?", "l'air", "a.b"])
    step = st.sampled_from([0.0, 0.2, 1.0, 6.0, 40.0, -0.3])

    @hypothesis.settings(max_examples=1500, deadline=None)
    @hypothesis.given(st.lists(st.lists(st.tuples(word, step, st.sampled_from([0.0, 0.3])), min_size=1, max_size=6),
                               max_size=5))
    def check(lines):
        at, cues = 1.0, []
        for line in lines:
            times = []
            for _word, pause, length in line:
                at = max(0.0, at + pause)
                times.append((at, at + length))
                at += length
            if any(b[0] < a[1] for a, b in zip(times, times[1:])):
                return
            cues.append(_cue(" ".join(w for w, _p, _l in line), *times))
        tidy = tidy_decoded_times(cues)
        assert " ".join(c["text"] for c in tidy) == " ".join(c["text"] for c in cues)
        assert [w["word"] for c in tidy for w in c["words"]] == [w["word"] for c in cues for w in c["words"]]
        assert all(c["start"] <= w["start"] <= w["end"] <= c["end"] for c in tidy for w in c["words"])
        assert all(c["start"] < c["end"] for c in tidy) or any(c["start"] == c["end"] for c in cues)
        assert not any(b["start"] - a["end"] >= LONG_PAUSE_S for c in tidy for a, b in zip(c["words"], c["words"][1:]))
        assert tidy_decoded_times(tidy) == tidy

    check()


@pytest.mark.parametrize("mode", ["whole", "range", "resume"])
def test_a_run_saves_and_writes_the_divided_lines(endpoint_case, monkeypatch, mode):
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.0)
    task = output_task(endpoint_case)
    if mode == "resume":
        tr._write_periodic_checkpoint(task, [{"start": 0.0, "end": 0.6, "text": "saved"}], 0.5, "en", 0.99, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (0.0, ""))
    if mode == "range":
        task.clip_end = 60.0
    install_model(monkeypatch, [
        Segment(0.5, 21.0, "So he gave", [Word(0.5, 1.0, "So"), Word(20.0, 20.5, "he"), Word(20.5, 21.0, "gave")]),
        Segment(20.9, 22.0, "up.", [Word(20.9, 22.0, "up.")]),
    ], duration=60.0)
    saved = []
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda task, segments, *a: saved.append(
        copy.deepcopy(segments if mode == "range" else cp.load_checkpoint(task.file_path)["segments"])) or 0)
    assert tr.resume_transcription(task) if mode == "resume" else tr.transcribe(task) is None
    lines = [("So", 0.5, 1.0), ("he gave", 20.0, 20.9), ("up.", 20.9, 22.0)]
    if mode == "resume":
        lines.insert(0, ("saved", 0.0, 0.5))
    assert _shape(saved[0]) == _shape(endpoint_case.writes[-1]) == lines


@pytest.mark.parametrize("text", ["گفت‌وگو بعدش", "开始结束", "one two"])
@pytest.mark.parametrize("resume", [False, True])
def test_pause_without_word_times_keeps_one_cue(endpoint_case, monkeypatch, text, resume):
    import faster_whisper.transcribe as fw
    from core import vad_window

    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    task = output_task(endpoint_case)
    if resume:
        tr._write_periodic_checkpoint(task, [{"start": 0., "end": .6, "text": "saved"}], 1., "en", .99, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (1., ""))
    raw = fw.Segment(id=1, seek=0, start=0., end=4., text=text, tokens=[1], avg_logprob=-.1,
                     compression_ratio=1., no_speech_prob=0., words=None, temperature=0.)
    chunks = [{"start": 0, "end": 32000}, {"start": 640000, "end": 672000}]
    with vad_window.clamp_vad_cue_bounds(400):
        restored = list(fw.restore_speech_timestamps(iter([raw]), chunks, 16000))
    install_model(monkeypatch, restored, duration=59. if resume else 60.)
    assert tr.resume_transcription(task) if resume else tr.transcribe(task) is None
    expected = [("saved", 0., .6), (text, 1., 43.)] if resume else [(text, 0., 42.)]
    assert _shape(endpoint_case.writes[-1]) == expected

@pytest.mark.parametrize("phrase", ["one two", "می‌روم خانه"])
@pytest.mark.parametrize("resume", [False, True])
def test_pause_inside_correction(endpoint_case, monkeypatch, phrase, resume):
    monkeypatch.setitem(tr.config, "corrections", phrase + " = first second")
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    task = output_task(endpoint_case)
    if resume:
        tr._write_periodic_checkpoint(task, [{"start": 0., "end": .6, "text": "saved"}], 1., "en", .99, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (0., ""))
    words = [Word(a, a + 1, w) for a, w in zip([2., 10., 20., 30.], ("before " + phrase + " after").split())]
    install_model(monkeypatch, [Segment(2., 31., "before " + phrase + " after", words)], duration=60.)
    assert tr.resume_transcription(task) if resume else tr.transcribe(task) is None
    cues = tr._apply_corrections(endpoint_case.writes[-1], None)[-3:]
    assert _shape(cues) == [("before", 2., 3.), ("first second", 10., 21.), ("after", 30., 31.)]
    assert [w["start"] for w in cues[1]["words"]] == [10., 20.]

def test_failed_phrase_lookup_still_splits(monkeypatch):
    monkeypatch.setitem(tr.config, "corrections", "one two = first second")
    monkeypatch.setattr(tr._corrections, "find_edits", lambda *args: 1 / 0)
    assert len(tr._tidy_for_corrections([_cue("one two", (0, 1), (10, 11))])) == 2
