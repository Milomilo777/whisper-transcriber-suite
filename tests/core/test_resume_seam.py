"""A resume hears the last saved lines again and adds only what comes after them."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from core import resume_seam


def _words(text, start=0.0, step=0.4):
    return [SimpleNamespace(word=f" {w}", start=round(start + i * step, 2), end=round(start + i * step + 0.35, 2))
            for i, w in enumerate(text.split())]


def _segment(text, start, end, words=None):
    return SimpleNamespace(text=text, start=start, end=end, words=words)


def _join(segments, saved, cursor, again=None):
    def refused():
        raise AssertionError("the saved lines were not recognised")

    return list(resume_seam.new_lines(iter(segments), saved, cursor, again or refused))


def _text(segments):
    return " ".join("".join(s.text for s in segments).split())


# --- where the second reading starts -----------------------------------------


def test_overlap_goes_back_over_whole_lines():
    saved = [{"start": 0.0, "end": 9.0, "text": "one"}, {"start": 9.0, "end": 14.0, "text": "two"},
             {"start": 14.0, "end": 17.0, "text": "three"}]
    start, text = resume_seam.overlap(saved, 17.0)
    assert (start, text.split()) == (9.0, ["two", "three"])


@pytest.mark.parametrize("saved", [
    [], ["junk"], [{"end": 50.0, "text": "no start"}], [{"start": 40.0, "end": 50.0, "text": "♪"}],
    [{"start": 1.0, "end": 50.0, "text": "a line far longer than Whisper writes"}],
])
def test_no_overlap_without_a_usable_line(saved):
    assert resume_seam.overlap(saved, 50.0) == (50.0, "")


# --- what is new ---------------------------------------------------------------


@pytest.mark.parametrize("timed", [True, False])
def test_nothing_is_added_when_the_last_word_only_ends_late(timed):
    text = "End of the goose that laid the golden eggs."
    words = _words(text)
    assert _join([_segment(text, 0.0, 3.5, words if timed else None)], text, 3.2) == []


@pytest.mark.parametrize("saved, rest", [
    ("He went home.", "And then he slept."),
    ("No, no,", "no, he said."),
    ("به خانه رفت.", "و بعد خوابید."),
    ("वह घर गया।", "और फिर सो गया।"),
])
@pytest.mark.parametrize("timed", [True, False])
def test_a_line_that_runs_over_the_saved_position_is_split(saved, rest, timed):
    line = f"{saved} {rest}"
    words = _words(line)
    cursor = words[len(saved.split()) - 1].end
    got = _join([_segment(f" {line}", 0.0, words[-1].end, words if timed else None)], saved, cursor)
    assert _text(got) == rest
    assert got[0].start >= cursor
    if timed:
        assert "".join(w.word for w in got[0].words).split() == rest.split()


def test_text_without_spaces_is_split_between_characters():
    line = "彼は家に帰りました。そして寝ました。"
    got = _join([_segment(line, 0.0, 6.0)], "彼は家に帰りました。", 3.4)
    assert _text(got) == "そして寝ました。"


def test_words_with_hyphens_and_apostrophes_are_recognised_in_parts():
    saved = "Quand vous aurez fini, vous plairait-il d'avancer ?"
    parts = " Quand| vous| aurez| fini| vous| plairez|-t|-il| d|'avancer| ?| La| marée| n|'attend| personne.".split("|")
    words = [SimpleNamespace(word=w, start=i * 0.3, end=i * 0.3 + 0.25) for i, w in enumerate(parts)]
    got = _join([_segment("".join(parts), 0.0, words[-1].end, words)], saved, 3.2)
    assert _text(got) == "La marée n'attend personne."


def test_a_second_reading_that_misses_the_start_is_still_recognised():
    saved = "One cold day in spring the fox came back to the farm and looked at the hen."
    heard = "and looked at the hen. She was gone."
    got = _join([_segment(heard, 5.7, 8.9, _words(heard, 5.7))], saved, 7.7)
    assert _text(got) == "She was gone."


@pytest.mark.parametrize("heard", ["Nobody knew where the hen had gone.", "the hen."])
def test_a_few_shared_words_are_not_enough_to_recognise_the_saved_text(heard):
    saved = "One cold day in spring the fox came back to the farm and looked at the hen."
    again = [_segment("Decoded once more.", 7.7, 9.0)]
    assert _join([_segment(heard, 4.0, 6.8, _words(heard, 4.0))], saved, 7.7, lambda: again) == again


def test_a_pause_inside_a_line_does_not_double_its_last_words():
    # Without word times the pause makes the saved words look later than they are.
    line = "He went home. Then he slept."
    assert _text(_join([_segment(line, 0.0, 30.0)], "He went home.", 2.0)) == "Then he slept."


@pytest.mark.parametrize("cursor, rest", [(1.1, "Then he slept."), (0.8, "Rome. Then he slept.")])
def test_the_times_settle_whether_a_word_read_differently_is_new(cursor, rest):
    line = "He went Rome. Then he slept."  # "Rome." begins at 0.8 s
    assert _text(_join([_segment(line, 0.0, 2.4, _words(line))], "He went back.", cursor)) == rest


def test_a_word_said_again_well_after_the_saved_position_is_kept():
    words = _words("He went home") + _words("today. We all slept.", 5.0)
    line = "He went home today. We all slept."
    got = _join([_segment(line, 0.0, 7.0, words)], "He went home today.", 1.6)
    assert _text(got) == "today. We all slept."


def test_marks_stay_with_their_line():
    lines = [_segment(" He went home . ♪", 0.0, 2.0), _segment(" ♪ ♪", 2.0, 3.0), _segment(" Then he slept.", 3.0, 5.0)]
    assert _join(lines, "He went home.", 2.0) == lines[1:]


def test_the_dash_of_a_new_speaker_stays():
    got = _join([_segment(" - He went home. - Alone?", 0.0, 3.0)], "- He went home.", 2.0)
    assert _text(got) == "- Alone?"


def test_words_after_the_saved_position_stay_when_the_saved_line_was_invented():
    words = _words("This is where the story ends.") + _words("Then he spoke once more.", 5.0)
    got = _join([_segment("This is where the story ends.", 0.0, 2.4, words[:6]),
                 _segment("Then he spoke once more.", 5.0, 7.0, words[6:])],
                "This is where the story ends. Thank you all.", 2.6)
    assert _text(got) == "Then he spoke once more."


def test_a_corrected_line_is_still_recognised():
    line = "Mister Smyth went to Lester today. And then?"
    words = _words(line)
    got = _join([_segment(line, 0.0, words[-1].end, words)], "Mr Smith went to Leicester today.", words[5].end)
    assert _text(got) == "And then?"


def test_another_text_falls_back_to_the_saved_position():
    closed = []

    def source():
        try:
            yield _segment("something else entirely was heard", 0.0, 2.0)
        finally:
            closed.append(True)

    again = [_segment("the rest", 2.0, 3.0)]
    assert list(resume_seam.new_lines(source(), "nobody knows this sentence", 2.0, lambda: again)) == again
    assert closed == [True]


def test_later_lines_are_not_held_back():
    def source():
        yield _segment("saved words here", 0.0, 2.0)
        yield _segment("first", 2.0, 6.0)
        yield _segment("second", 6.0, 9.0)
        raise AssertionError("read further than needed")

    lines = resume_seam.new_lines(source(), "saved words here", 2.0, lambda: [])
    assert [next(lines).text, next(lines).text] == ["first", "second"]


def test_lines_heard_before_a_decoder_error_are_not_lost():
    def source():
        yield _segment("saved words here and one more", 0.0, 3.0)
        raise RuntimeError("decoder stopped")

    lines = resume_seam.new_lines(source(), "saved words here", 1.5, lambda: [])
    assert _text([next(lines)]) == "and one more"
    with pytest.raises(RuntimeError, match="decoder stopped"):
        next(lines)


@pytest.mark.parametrize("timed", [True, False])
@pytest.mark.parametrize("line", ["You see.", "They were in the house, but the injured were not there."])
def test_a_line_that_is_over_before_the_saved_position_is_not_new(line, timed):
    lines = [_segment("He went home and slept.", 0.0, 3.0, _words("He went home and slept.") if timed else None),
             _segment(line, 3.2, 4.6, _words(line, 3.2, 0.1) if timed else None)]
    assert _join(lines, "He went home and slept.", 4.9) == []
    after = _segment("Next day.", 5.0, 7.0)
    assert _join([*lines, after], "He went home and slept.", 4.9) == [after]


def test_a_reworded_last_sentence_adds_nothing():
    heard = [_segment("The show at the school was good.", 0.0, 2.0), _segment("Written in fifth grade.", 2.0, 5.05)]
    assert _join(heard, "The show at the school was good. For children.", 5.0) == []


@pytest.mark.parametrize("saved, line, cursor, rest", [
    ("It was founded in 1999", "It was founded in nineteen ninety nine by two brothers.", 2.8, "by two brothers."),
    ("It costs about $5.", "It costs about five dollars. Good.", 2.0, "Good."),
    ("Sales went up by 30%.", "Sales went up by 30 percent. Then they fell.", 2.4, "Then they fell."),
    ("The bus leaves at 1030", "The bus leaves at ten thirty in the morning.", 2.4, "in the morning."),
    ("He came to the USA.", "He came to the United States of America. Then he left.", 3.2, "Then he left."),
])
def test_words_that_end_before_the_saved_position_are_not_new(saved, line, cursor, rest):
    words = _words(line)
    got = _join([_segment(line, 0.0, words[-1].end, words)], saved, cursor)
    assert _text(got) == rest
    assert got[0].start >= cursor


def test_a_short_new_word_at_the_saved_position_stays():
    words = _words("He went home.") + [SimpleNamespace(word=" I", start=1.13, end=1.21)] + _words("slept.", 1.25)
    assert _text(_join([_segment("He went home. I slept.", 0.0, 1.6, words)], "He went home.", 1.15)) == "I slept."


def test_a_line_with_broken_times_reaches_the_callers_check():
    broken = _segment("and one more", float("nan"), 3.0)
    assert _join([_segment("saved words here", 0.0, 1.5), broken], "saved words here", 1.5) == [broken]


# --- any text, any division into lines -----------------------------------------


def test_joining_never_loses_doubles_or_reorders_a_word():
    pytest.importorskip("hypothesis")
    from hypothesis import given, settings
    from hypothesis import strategies as st

    word = st.text(alphabet="abeio'- سلامخوب कखगाि ёжшщ".replace(" ", ""), min_size=1, max_size=7).filter(
        resume_seam._letters)

    @settings(max_examples=400, deadline=None)
    @given(st.data())
    def check(data):
        spoken = data.draw(st.lists(word, min_size=2, max_size=25))
        cut = data.draw(st.integers(1, len(spoken)))
        words, at = [], 0.0
        for w in spoken:
            at += data.draw(st.sampled_from([0.0, 0.05, 0.6]))
            words.append(SimpleNamespace(word=f" {w}", start=at, end=at + 0.08 * len(w) + 0.1))
            at = words[-1].end
        # The saved position is what an earlier reading took for the end of the last saved word.
        cursor = max(0.0, words[cut - 1].end + data.draw(st.floats(-0.3, 0.3)))
        if cut < len(words):  # A word that is over by then would belong to the saved time.
            cursor = min(cursor, words[cut].start + 0.09)
        # The second reading may miss a few of the first saved words.
        heard = words[data.draw(st.integers(0, cut // 4)):]
        breaks = sorted(data.draw(st.sets(st.integers(1, len(heard)))) | {len(heard)})
        lines = [heard[a:b] for a, b in zip([0, *breaks], breaks) if a < b]
        segments = [_segment("".join(w.word for w in line), line[0].start, line[-1].end, line) for line in lines]
        before = repr(segments)

        got = _join(segments, " ".join(spoken[:cut]), cursor)

        assert _text(got).split() == spoken[cut:]
        assert [w.word.strip() for s in got for w in s.words] == spoken[cut:]
        starts = [w.start for s in got for w in s.words]
        assert starts == sorted(starts) and all(t >= cursor for t in starts)
        assert all(s.start <= s.end and s.start <= s.words[0].start for s in got)
        # The engine's lines are not changed, and a second pass gives the same.
        assert repr(segments) == before
        assert repr(_join(segments, " ".join(spoken[:cut]), cursor)) == repr(got)
        assert _join(got, "", cursor) == got

    check()


# --- the whole resume ------------------------------------------------------------


@pytest.fixture
def resume(monkeypatch, tmp_path):
    """Run a real resume with a model that invents a line when it gets only the last syllable."""
    import core._checkpoint as cp
    import core.config as cfg
    import core.transcriber as t
    from core.task import TranscriptionTask

    monkeypatch.setattr(cfg, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setitem(t.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setattr(t, "PIPELINE", None)
    monkeypatch.setattr(t, "MODEL_READY", True)
    monkeypatch.setattr(t, "MODEL_ERROR", None)
    monkeypatch.setattr(t, "_run_post_pipeline", lambda *a, **kw: 0)
    monkeypatch.setattr(t, "_write_chapter_sidecar", lambda *a: None)
    monkeypatch.setattr(t, "get_duration", lambda _p: 60.0)
    audio = tmp_path / "talk.wav"
    audio.write_bytes(b"\0" * 16)
    written, starts = [], []
    monkeypatch.setattr(t, "_write_outputs", lambda base, segs, *a, **kw: written.append(list(segs)) or [])

    def cut(source, start, _folder):
        # Times of a cut made in a cut count from the start of the first one.
        starts.append(start if source == str(audio) else starts[-1] + start)
        path = tmp_path / f"slice{len(starts)}.wav"
        path.write_bytes(b"\0")
        return str(path)

    monkeypatch.setattr(t, "_slice_audio_from", cut)

    def run(saved, cursor, heard, during=None, stray=True):
        class Model:
            def transcribe(self, _audio, **_kw):
                lines = [_segment(text, a - starts[-1], b - starts[-1]) for a, b, text in heard
                         if a >= starts[-1] - 1e-6]
                if stray and starts[-1] == cursor:
                    lines.insert(0, _segment("Thanks for watching.", 0.2, 2.0))
                found = iter(lines) if during is None else during(task, lines)
                return found, SimpleNamespace(language="en", language_probability=0.9)

        monkeypatch.setattr(t, "MODEL", Model())
        task = TranscriptionTask(str(audio))
        with t._runtime_overrides_scope(task):
            fingerprint = cp.config_fingerprint(t.config)
            model = str(t.config.get("model", {}).get("name", "")) or str(t.config.get("whisper_model", ""))
        cp.write_checkpoint(str(audio), backend="faster_whisper", model_name=model, language="en",
                            language_probability=0.9, cfg_fingerprint=fingerprint, last_end_time=cursor,
                            segments=saved, checkpoint_time=time.time())
        assert t.resume_transcription(task) is True
        return written[-1]

    run.starts = starts
    run.saved_text = lambda: [s["text"] for s in cp.load_checkpoint(str(audio))["segments"]]
    run.written = written
    return run


SAVED = [{"start": 40.0, "end": 47.0, "text": "The hen was like all other hens."},
         {"start": 47.0, "end": 50.0, "text": "End of the golden eggs."}]


def test_resume_near_the_end_adds_no_invented_line(resume):
    heard = [(40.0, 47.0, "The hen was like all other hens."), (47.0, 50.4, "End of the golden eggs.")]
    assert resume(SAVED, 50.0, heard) == SAVED


def test_resume_in_the_middle_goes_on_with_the_next_word(resume):
    corrected = [dict(SAVED[0], text="The hen was like ALL other hens!", speaker="Ann"), SAVED[1]]
    heard = [(40.0, 47.0, "The hen was like all other hens."),
             (47.0, 53.5, "End of the golden eggs. And now the next one."), (53.5, 56.0, "It is short.")]
    got = resume(corrected, 50.0, heard)
    assert got[:2] == corrected
    assert [s["text"] for s in got[2:]] == ["And now the next one.", "It is short."]
    assert 50.0 <= got[2]["start"] <= 51.0 and got[2]["end"] == 53.5


HEARD = [(40.0, 47.0, "The hen was like all other hens."),
         (47.0, 53.5, "End of the golden eggs. And now the next one."), (53.5, 56.0, "It is short.")]


def test_a_cancel_in_the_repeated_seconds_keeps_the_saved_progress(resume):
    def cancelled(task, lines):
        yield lines[0]
        task.cancelled = True

    with pytest.raises(IndexError):  # no transcript was written
        resume(SAVED, 50.0, HEARD, cancelled)
    assert resume.saved_text() == [s["text"] for s in SAVED]


def test_a_decoder_error_after_the_repeated_seconds_keeps_the_new_lines(resume):
    def stops(_task, lines):
        yield from lines[:2]
        raise RuntimeError("decoder stopped")

    with pytest.raises(RuntimeError, match="decoder stopped"):
        resume(SAVED, 50.0, HEARD, stops)
    assert resume.saved_text() == [s["text"] for s in SAVED] + ["And now the next one."]


def test_an_unknown_text_is_decoded_once_more_from_the_saved_position(resume):
    other = [(40.0, 47.0, "Nobody said this before today."), (47.0, 50.0, "Quite another sentence here."),
             (50.0, 55.0, "The new part.")]
    got = resume(SAVED, 50.0, other, stray=False)
    assert got == SAVED + [{"start": 50.0, "end": 55.0, "text": "The new part."}]
    assert resume.starts == [40.0, 50.0]
