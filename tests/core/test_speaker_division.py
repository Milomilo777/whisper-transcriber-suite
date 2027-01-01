"""A decoded line of up to 30 s can hold several speakers: it is divided where the voice changes."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from core import segment_ops as ops
from core import transcriber as tr
from core.diarization import DiarSegment as Turn, assign_speakers_to_segments
from core.subtitle_split import divide_at_speaker_changes
from tests.core.test_transcription_endpoint_bounds import Segment, Word, endpoint_case, output_task  # noqa: F401

POST_PIPELINE = tr._run_post_pipeline  # the shared fixture replaces it
HALF_SPACE = "\u0645\u06cc\u200c\u0631\u0648\u0645"  # a Persian verb with its half-space


def line(text, step=.4, *, key="_subtitle_words", joiner=" ", gaps=None, **more):
    """A line whose words last ``step`` seconds each; ``gaps`` gives pauses before single words."""
    words, now = [], 0.
    for index, word in enumerate(text.split(" ") if isinstance(text, str) else text):
        now += (gaps or {}).get(index, 0)
        words.append(dict(word=word, start=round(now, 3), end=round(now + step, 3), probability=.5 + index / 1000))
        now += step
    return {"start": 0., "end": round(now, 3), "text": joiner.join(w["word"] for w in words), key: words, **more}


def shown(rows):
    return [(r.get("speaker"), r["text"]) for r in rows]


def divided(row, *turns, **options):
    rows, whole = divide_at_speaker_changes([row], [Turn(*t) for t in turns], **options)
    assign_speakers_to_segments(whole, [Turn(*t) for t in turns])
    return rows


def test_two_readers_in_one_line_get_their_own_names():
    row = line("This is the first voice. And here the second one speaks. The first comes back now.")
    before = copy.deepcopy(row)
    rows = divided(row, (0, 2, "A"), (2, 4.4, "B"), (4.4, 7, "A"))
    assert shown(rows) == [("A", "This is the first voice."), ("B", "And here the second one speaks."),
                           ("A", "The first comes back now.")]
    assert [(r["start"], r["end"]) for r in rows] == [(0., 2.), (2., 4.4), (4.4, 6.4)]
    assert row == before and all("_subtitle_words" in r and "words" not in r for r in rows)


@pytest.mark.parametrize("change", [1.5, 1.8, 2.2, 2.6])
def test_cut_moves_to_the_sentence_end_near_the_change(change):
    row = line("This is the first voice. And here the second one speaks.")
    assert shown(divided(row, (0, change, "A"), (change, 9, "B"))) == [
        ("A", "This is the first voice."), ("B", "And here the second one speaks.")]


def test_cut_prefers_a_pause_near_the_change():
    row = line("so that is what we did then yes but why did you", gaps={7: .5})
    assert shown(divided(row, (0, 2.3, "A"), (2.3, 9, "B"))) == [
        ("A", "so that is what we did then"), ("B", "yes but why did you")]


@pytest.mark.parametrize("turns", [
    [(0, 1.6, "A"), (1.6, 2, "B"), (2, 9, "A")],     # one wrong word in the sentence
    [(0, 9, "A"), (1.2, 3.2, "B")],                  # a second voice under the speech
    [(0, 8.9, "A"), (4.2, 4.4, "B"), (4.5, 4.7, "B"), (4.9, 5.1, "B")],
    [(.3, 9, "A"), (0, .3, "B")],                    # a wrong start
])
def test_short_overlap_or_blip_does_not_chop_a_sentence(turns):
    row = line("The long sentence of this speaker goes on and on without any real answer")
    assert shown(divided(row, *turns)) == [("A", row["text"])]


@pytest.mark.parametrize("more", [
    dict(translation="Eins zwei drei vier"), dict(recognized_text="one"), dict(unspaced_break=dict(offset=3, edge="ab")),
])
def test_line_with_a_second_text_keeps_one_name(more):
    row = line("One two three four five. Six seven eight nine ten eleven.", **more)
    assert divided(row, (0, 2, "A"), (2, 9, "B")) == [dict(row, speaker="B")]


@pytest.mark.parametrize("spoil", [
    lambda row: row.pop("_subtitle_words"),
    lambda row: row["_subtitle_words"].pop(3),
    lambda row: row["_subtitle_words"][4].update(start=float("nan")),
    lambda row: row["_subtitle_words"][4].update(start=.1, end=.2),
    lambda row: row["_subtitle_words"].__setitem__(4, None),
    lambda row: row.update(text=row["text"].replace("Six", "Sex")),
])
def test_line_without_usable_word_times_keeps_one_name(spoil):
    row = line("One two three four five. Six seven eight nine ten eleven.")
    spoil(row)
    assert shown(divided(row, (0, 2, "A"), (2, 9, "B"))) == [("B", row["text"])]


def test_one_speaker_changes_no_line():
    rows = [line("One two three. Four five six."), dict(start=9., end=9.5, text="x")]
    out, whole = divide_at_speaker_changes(rows, [Turn(0, 1.2, "A"), Turn(1.5, 9, "A")])
    assert all(a is b is c for a, b, c in zip(out, whole, rows))


def test_numbers_and_corrected_phrases_stay_together():
    row = line(["about", "3", ".5", "metres", "of", "Gwat", "Sau", "and", "then", "some", "more"], joiner=" ")
    row["text"] = row["text"].replace("3 .5", "3.5")
    text = row["text"]
    parts = divided(row, (0, .8, "A"), (.8, 9, "B"))
    assert [p["text"] for p in parts] in ([text], ["about", text[6:]], ["about 3.5", text[10:]])
    at = text.index("Gwat")
    parts = divided(row, (0, 2.4, "A"), (2.4, 9, "B"), keep=lambda text: [(at, at + 8)])
    assert len(parts) == 2 and any("Gwat Sau" in p["text"] for p in parts)


def test_marks_and_confidence_stay_valid():
    row = line("One two three four five. Six seven eight nine ten.", key="words", suspect=True,
               suspect_reason="repetition", marked=True, language="en")
    left, right = divided(row, (0, 2, "A"), (2, 9, "B"))
    assert left["words"] + right["words"] == row["words"]
    assert left["marked"] is True and "marked" not in right
    assert all(p["suspect"] and p["language"] == "en" for p in (left, right))


def test_a_long_recording_in_one_line_stays_fast():
    import time

    row = line(" ".join(["One two three four five."] * 4000))
    turns = [(i * 2., i * 2. + 2, "AB"[i % 2]) for i in range(4000)]
    begin = time.perf_counter()
    assert len(divided(row, *turns)) == 4000
    assert time.perf_counter() - begin < 20


# --- through the finished pipeline -----------------------------------------------------------------

@pytest.fixture
def two_voices(endpoint_case, monkeypatch):  # noqa: F811
    from core import diarization

    monkeypatch.setattr(tr, "_run_post_pipeline", POST_PIPELINE)
    monkeypatch.setitem(tr.config, "diarization_enabled", True)
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setitem(tr.config, "vad_enabled", True)
    monkeypatch.setattr(tr, "_pcm_duration", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    monkeypatch.setattr(diarization, "is_available", lambda: True)
    monkeypatch.setattr(diarization, "diarize", lambda *a, **kw: [
        Turn(0., 2., "Speaker 01"), Turn(2., 4., "Speaker 02"), Turn(4., 6., "Speaker 01")])
    saved, write = [], tr._write_periodic_checkpoint

    def checkpoint(task, segments, *args, **kwargs):
        if kwargs.get("transcription_completed"):
            saved.append(copy.deepcopy(segments))
        return write(task, segments, *args, **kwargs)

    monkeypatch.setattr(tr, "_write_periodic_checkpoint", checkpoint)
    return saved


def decoded(monkeypatch, tokens, joiner, language):
    def run(audio, **options):
        times = [Word(round(i * .4, 2), round(i * .4 + .4, 2), w) for i, w in enumerate(tokens)]
        seg = Segment(0., 6., joiner.join(tokens), times if options["word_timestamps"] else None)
        return iter([seg]), SimpleNamespace(language=language, language_probability=.95, duration=6.)

    model = SimpleNamespace(transcribe=run)
    monkeypatch.setattr(tr, "MODEL", model)
    monkeypatch.setattr(tr, "PIPELINE", model)


@pytest.mark.parametrize("formats", [["json"], ["srt", "json", "txt"]])
@pytest.mark.parametrize("language,joiner,word,stop", [
    ("en", " ", "home", "."), ("fa", " ", HALF_SPACE, "."), ("ja", "", "\u5bb6\u3078", "\u3002")])
def test_batched_job_saves_each_turn_with_its_name(endpoint_case, monkeypatch, two_voices, formats,  # noqa: F811
                                                   language, joiner, word, stop):
    tokens = [word + (stop if i % 5 == 4 else "") for i in range(15)]
    decoded(monkeypatch, tokens, joiner, language)
    task = output_task(endpoint_case)
    task.output_formats = formats
    tr.transcribe(task)
    saved = json.loads(endpoint_case.audio.with_suffix(".json").read_text("utf8"))
    assert [(r["speaker"], r["start"], r["end"]) for r in saved] == [
        ("Speaker 01", 0., 2.), ("Speaker 02", 2., 4.), ("Speaker 01", 4., 6.)]
    assert joiner.join(r["text"] for r in saved) == joiner.join(tokens)
    assert not any("words" in key for r in saved for key in r)
    # The finished text was safe before the speaker step: undivided, ready to run that step again.
    (row,), = two_voices
    assert row["text"] == joiner.join(tokens) and "speaker" not in row and len(row["_subtitle_words"]) == 15


def test_failed_division_still_labels_and_saves(endpoint_case, monkeypatch, two_voices):  # noqa: F811
    from core import subtitle_split

    tokens = ["home"] * 15
    decoded(monkeypatch, tokens, " ", "en")
    monkeypatch.setattr(subtitle_split, "_speaker_parts", lambda *a: 1 / 0)
    tr.transcribe(output_task(endpoint_case))
    row, = json.loads(endpoint_case.audio.with_suffix(".json").read_text("utf8"))
    assert row["text"] == " ".join(tokens) and row["speaker"] == "Speaker 01"


# --- properties ------------------------------------------------------------------------------------

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

MARKS = ["", "", "", ".", ",", "?", "\u060c", "\u061f"]
SPACED = st.sampled_from(["a", "no", "word", "3", "5%", "it's", "home-made", HALF_SPACE, "\u062f\u0631",
                          "\u06a9\u062a\u0627\u0628\u200c\u0647\u0627", "\u0645\u064f\u062f\u064e\u0631\u0651\u0650\u0633"])
UNSPACED = st.sampled_from(["\u4f60\u597d", "\u5417", "\u4e16\u754c", "\u3042\u3044", "\u3063\u3066", "3", "AI",
                            "\u3002", "\u3001", "\uff1f", "\u300d"])
SETTINGS = settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@st.composite
def cases(draw):
    spaced = draw(st.booleans())
    units = draw(st.lists(SPACED if spaced else UNSPACED, min_size=2, max_size=25))
    if spaced:
        units = [u + draw(st.sampled_from(MARKS)) for u in units]
    words, now = [], draw(st.integers(0, 30))
    start = now / 10
    for unit in units:
        now += draw(st.sampled_from([0, 0, 0, 1, 4, 20]))
        length = draw(st.integers(0, 12))
        words.append(dict(word=unit, start=now / 10, end=(now + length) / 10, probability=draw(st.floats(0, 1))))
        now += length
    row = {"start": start, "end": (now + draw(st.integers(1, 20))) / 10, "text": (" " if spaced else "").join(units),
           draw(st.sampled_from(["words", "_subtitle_words"])): words}
    turns = []
    for _ in range(draw(st.integers(1, 9))):
        a, n = draw(st.integers(0, now + 10)), draw(st.integers(1, 60))
        turns.append(Turn(a / 10, (a + n) / 10, draw(st.sampled_from("ABC"))))
    return row, turns


def rejoined(parts, field=None):
    whole = {k: v for k, v in parts[0].items() if k != "speaker"}
    for part in parts[1:]:
        whole = ops.join_viewer_cues(whole, {k: v for k, v in part.items() if k != "speaker"})
    return whole


@SETTINGS
@given(cases())
def test_no_word_is_lost_doubled_moved_or_changed(case):
    row, turns = case
    before = copy.deepcopy(row)
    parts, whole = divide_at_speaker_changes([row], turns)
    assert row == before
    if len(parts) == 1:
        assert parts[0] is row is whole[0]
        return
    assert not whole
    key = "words" if "words" in row else "_subtitle_words"
    assert [w for p in parts for w in p[key]] == row[key]
    # The same join that the viewer uses gives the line back, spaces and half-spaces included.
    assert rejoined([{k: v for k, v in p.items() if k != "_subtitle_words"} for p in parts])["text"] == row["text"]
    for part in parts:
        assert "".join(part["text"].split()) == "".join(w["word"] for w in part[key])


@SETTINGS
@given(cases())
def test_times_grow_and_the_ends_stay(case):
    row, turns = case
    parts, _ = divide_at_speaker_changes([row], turns)
    assert (parts[0]["start"], parts[-1]["end"]) == (row["start"], row["end"])
    for part in parts:
        assert round(part["start"] * 1000) < round(part["end"] * 1000)
    for left, right in zip(parts, parts[1:]):
        assert left["end"] <= right["start"]


@SETTINGS
@given(cases())
def test_neighbouring_parts_have_different_heard_speakers(case):
    row, turns = case
    parts, whole = divide_at_speaker_changes([row], turns)
    if whole:
        return
    for left, right in zip(parts, parts[1:]):
        assert left["speaker"] != right["speaker"]
    for part in parts:
        # Long enough to survive the clean-up of micro cues, and its own speaker is heard in it.
        assert part["end"] - part["start"] > .3
        assert any(t.speaker == part["speaker"] and t.start < part["end"] and t.end > part["start"] for t in turns)


@SETTINGS
@given(cases())
def test_division_never_lowers_the_time_with_the_right_voice(case):
    row, turns = case

    def heard(rows):
        ticks = set()
        for part in rows:
            for t in turns:
                if t.speaker == part.get("speaker"):
                    for w in part.get("words") or part["_subtitle_words"]:
                        ticks.update(range(round(max(w["start"], t.start) * 10), round(min(w["end"], t.end) * 10)))
        return len(ticks)

    parts, whole = divide_at_speaker_changes([row], turns)
    if whole:
        return
    for name in {t.speaker for t in turns}:
        assert heard(parts) > heard([dict(row, speaker=name)])


@pytest.mark.parametrize("word", ["Ja.", "\u0628\u0644\u0647.", "\u306f\u3044\u3002"])
def test_short_reply_beside_a_divided_line_survives(word):
    from core.loop_guard import collapse_micro_cues

    def timed(a, b, text):
        return dict(word=text, start=a, end=b, probability=.9)

    rows = [dict(start=0., end=.24, text=word, _subtitle_words=[timed(0., .24, word)]),
            dict(start=.24, end=2.6, text=word + " Nein.", _subtitle_words=[timed(.24, 1.2, word), timed(1.2, 2.6, "Nein.")])]
    turns = [Turn(0, 1.2, "A"), Turn(1.2, 2.6, "B")]
    out, whole = divide_at_speaker_changes(rows, turns)
    assign_speakers_to_segments(whole, turns)
    assert [r["text"] for r in collapse_micro_cues(out)] == [word, word, "Nein."]


def test_measured_times_move_with_a_late_track():
    row = line("One two three. Four five six.")
    moved = copy.deepcopy(row)
    tr._move_to_media_timeline({"segments": [moved]}, 10.)
    assert [w["start"] for w in moved["_subtitle_words"]] == pytest.approx([w["start"] + 10 for w in row["_subtitle_words"]])
    assert len(divided(moved, (10, 11.2, "A"), (11.2, 19, "B"))) == 2
