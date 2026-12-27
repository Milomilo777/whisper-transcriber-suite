"""A resume hears the last saved lines again and adds only what comes after them."""
from __future__ import annotations

import time
from itertools import product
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


@pytest.mark.parametrize("timed", [True, False])
@pytest.mark.parametrize("saved, line", [
    ("Hallelujah, hallelujah.", "Hallelujah, hallelujah."), ("They said no.", "They said no."),
    ("The man and the dog.", "The man and the bird flew away."),
])
def test_nothing_is_a_repeat_when_nothing_was_heard_before_the_saved_position(saved, line, timed):
    lines = [_segment(line, 3.2, 6.0, _words(line, 3.2) if timed else None)]
    assert _join(lines, saved, 3.0) == lines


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


@pytest.mark.parametrize("start, end, new", [(1.5, 2.05, False), (1.3, 2.4, True)])
def test_a_surplus_word_is_old_only_when_it_is_over_about_then(start, end, new):
    words = [*_words("Up by 30", 0.0), SimpleNamespace(word=" percent.", start=start, end=end)]
    got = _join([_segment("Up by 30 percent.", 0.0, end, words)], "Up by 30%.", 2.0)
    assert _text(got) == ("percent." if new else "")


def test_a_later_word_that_only_resembles_a_saved_one_is_kept():
    words = _words("We all went") + _words("then we slept.", 2.0)
    line = "We all went then we slept."
    assert _text(_join([_segment(line, 0.0, 3.2, words)], "We all went there.", 1.2)) == "then we slept."


def test_a_word_that_begins_just_after_the_saved_position_can_be_old():
    line = "He went home. Then he slept."  # "home." begins at 0.8 s
    assert _text(_join([_segment(line, 0.0, 2.4, _words(line))], "He went home.", 0.7)) == "Then he slept."


def test_a_word_read_as_two_is_recognised():
    assert _text(_join([_segment("He liked foot ball and tennis", 0.0, 3.0)], "He liked football", 1.5)) == "and tennis"


def test_a_short_new_word_at_the_saved_position_stays():
    words = _words("He went home.") + [SimpleNamespace(word=" I", start=1.13, end=1.21)] + _words("slept.", 1.25)
    assert _text(_join([_segment("He went home. I slept.", 0.0, 1.6, words)], "He went home.", 1.15)) == "I slept."


@pytest.mark.parametrize("saved, line, cursor, rest", [
    ("Sales went up by 30%.", " Sales went up by 30 percent. Then they went down.", 3.0, "Then they went down."),
    ("It costs about $5.", " It costs about five dollars. That is good.", 3.0, "That is good."),
    ("He went home.", " He went home and slept. Then he woke.", 1.2, "and slept. Then he woke."),
    ("He went home", " He went home and slept. Then he woke.", 2.2, "and slept. Then he woke."),
])
def test_without_word_times_a_finished_sentence_ends_at_the_nearer_sentence_end(saved, line, cursor, rest):
    assert _text(_join([_segment(line, 0.0, 5.0)], saved, cursor)) == rest


def test_without_word_times_a_finished_sentence_may_end_with_its_line():
    after = _segment(" Then they went down.", 3.4, 5.0)
    assert _join([_segment(" Sales went up by 30 percent", 0.0, 3.4), after], "Sales went up by 30%.", 3.2) == [after]


@pytest.mark.parametrize("saved, heard, ending", [
    ("I said yes.", "I said yes NO!", "NO!"),
    ("اجازه می‌دهم.", "اجازه می‌دهم نه!", "نه!"),
    ("我觉得今天没有问题。", "我觉得今天没有问题 对。", "对。"),
    ("انتهى العمل؟", "انتهى العمل لا!", "لا!"),
    ("Tôi đã nói rồi.", "tôi đã nói rồi không!", "không!"),
    ("I said yes.", "I said yes. NO!", "NO!"),
    ("I said yes.", "I said yes", ""),
    ("I said yes.", "I said yes!", ""),
    ("我觉得今天没有问题。", "我觉得今天没有问题", ""),
    ("اجازه می‌دهم.", "اجازه می‌دهم", ""),
])
def test_resume_keeps_a_short_unmatched_ending(resume, saved, heard, ending):
    prior = [{"start": 0., "end": 4.5, "text": saved}]
    result = resume(prior, 4.5, [(0., 5., heard)], word_timestamps=False)
    assert result[:1] == prior
    assert [cue["text"] for cue in result[1:]] == ([ending] if ending else [])
    if ending:
        assert 4.5 <= result[1]["start"] < result[1]["end"] == 5.
    assert resume.starts == [0.]


@pytest.mark.parametrize("cursor, end", [(4.5, 5.), (29.5, 30.)])
def test_join_keeps_exact_prefix_with_or_without_a_sentence_break(cursor, end):
    line = _segment("I said yes NO!", 0., end)
    for saved in ("I said yes", "I said yes."):
        assert _text(_join([line], saved, cursor)) == "NO!"


@pytest.mark.parametrize("saved, heard, ending", [
    ("I said yes.", "I said yes, NO!", "NO!"),
    ("I said “yes.”", "I said yes NO!", "NO!"),
    ("You know, I said yes.", "You know I said yes NO!", "NO!"),
    ("اجازه می‌دهم.", "اجازه می‌دهم، نه!", "نه!"),
    ("اجازه می‌دهم.", "اجازه میدهم نه!", "نه!"),
    ("他说可以。", "他说可以，不！", "不！"),
    ("Up by 30%.", "Up by 30 percent, NO!", "NO!"),
    ("قیمت ۳۰٪.", "قیمت ۳۰ درصد، نه!", "نه!"),
    ("Up by 30 %.", "Up by 30 % NO!", "NO!"),
    ("قیمت ۳۰ ٪.", "قیمت ۳۰ ٪ نه!", "نه!"),
    ("En hausse de 30\u00a0%.", "En hausse de 30 % non!", "non!"),
    ("Up by 30%.", "Up by 30 percent.", ""),
    ("قیمت ۳۰٪.", "قیمت ۳۰ درصد.", ""),
])
def test_untimed_ending_distinguishes_pauses_from_expanded_units(saved, heard, ending):
    assert _text(_join([_segment(heard, 0., 5.)], saved, 4.5)) == ending


@pytest.mark.parametrize("saved, heard, kept", [
    ("I said yes.", "I said yeah NO!", "NO!"),
    ("I said yes.", "And I said yes NO!", "NO!"),
    ("We agreed on Tuesday.", "We agree on Tuesday not Wednesday", "not Wednesday"),
    ("He is guilty.", "He's guilty NOT!", "NOT!"),
    ("اجازه می‌دهم.", "اجازه میدم نه!", "نه!"),
    ("我觉得今天没有问题。", "我觉得今天没问题 不对。", "不对。"),
    ("It costs 30%.", "It costs 30 percent NO!", "NO!"),
    ("It costs $5.", "It costs five dollars NO!", "NO!"),
    ("It costs $5.", "It costs 5 dollars NO!", "NO!"),
    ("It costs $5.", "It cost $5 NO!", "NO!"),
    ("It cost 30%.", "It costs 30% NO!", "NO!"),
    ("We had COVID-19.", "We had covid nineteen not flu.", "not flu."),
    ("He picked (room 5).", "He picks room 5 NO!", "NO!"),
    ("他今年25。", "她今年25不。", "不。"),
    ("سنش «۲۵».", "سن او ۲۵ نه!", "نه!"),
    ("عمرش ۲۵؟", "عمر او ۲۵ نه!", "نه!"),
])
def test_an_untimed_ending_survives_a_slightly_different_reading(saved, heard, kept):
    """A word said twice is better than a word lost."""
    assert _text(_join([_segment(heard, 0., 5.)], saved, 4.5)).endswith(kept)


@pytest.mark.parametrize("saved, heard, ending", [
    ("Up by 30%", "Up by 30 percent.", ""),
    ("قیمت ۳۰٪", "قیمت ۳۰ درصد.", ""),
    ("I said yes", "I said yes NO!", "NO!"),
])
def test_long_untimed_lines_without_a_sentence_stop(saved, heard, ending):
    assert _text(_join([_segment(heard, 0., 10.)], saved, 9.5)) == ending


@pytest.mark.parametrize("timed", [True, False])
@pytest.mark.parametrize("saved, line, cursor, rest", [
    ("It was founded in nineteen ninety nine", "It was founded in 1999 by two brothers.", 1.9, "by two brothers."),
    ("Il a vécu trois ou quatre siècles", "Il a vécu 3-4 siècles avant nous.", 1.95, "avant nous."),
])
def test_a_new_word_does_not_stand_for_a_saved_one(saved, line, cursor, rest, timed):
    words = _words(line)
    got = _join([_segment(line, 0.0, words[-1].end, words if timed else None)], saved, cursor)
    assert _text(got) == rest


def test_a_number_in_text_without_spaces_is_not_divided():
    saved = "それはキャンプ・デイビッド・ゴーリーです"
    got = _join([_segment("それはキャンプ・デイビッド・ゴリ1970年代後半の米中関係", 0.0, 6.0)], saved, 3.4)
    assert _text(got) == "1970年代後半の米中関係"
    # From a real resume: the new line begins before the saved position.
    lines = [_segment("1978年のキャンプ・デイビッド合意", 5.9, 11.3), _segment("1970年代後半の米中関係の正常化", 11.3, 16.0)]
    assert _text(_join(lines, "1978年のキャンプ・デイビッド・ゴーリー", 11.86)) == lines[1].text
    assert resume_seam._split("約1,970年にAI 3.5版") == ["約", "1,970", "年", "に", "AI", " ", "3.5", "版"]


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
        cursor = max(words[cut - 1].start + 0.01, words[cut - 1].end + data.draw(st.floats(-0.3, 0.3)))
        if cut < len(words):  # A word that is over by then would belong to the saved time.
            cursor = min(cursor, words[cut].start + 0.09)
        # The second reading may miss a few of the first saved words. When a new word resembles a saved one,
        # nobody can tell then which of them is missing.
        apart = not any(resume_seam._difference(*map(resume_seam._letters, pair)) <= 0.5
                        for pair in product(spoken[:cut], spoken[cut:]))
        heard = words[data.draw(st.integers(0, cut // 4 if apart else 0)):]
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


def test_a_reading_that_differs_adds_no_old_word_and_loses_no_later_one():
    pytest.importorskip("hypothesis")
    from hypothesis import given, settings
    from hypothesis import strategies as st

    word = st.text(alphabet="abei\u0633\u0644\u0645\u0436", min_size=1, max_size=6)
    unspaced = st.text(alphabet="\u5f7c\u306f\u5bb6\u306b19", min_size=1, max_size=3)

    @settings(max_examples=400, deadline=None)
    @given(st.data())
    def check(data):
        spoken = data.draw(st.lists(st.one_of(word, unspaced), min_size=1, max_size=20))
        saved = " ".join(data.draw(st.lists(st.one_of(word, st.sampled_from(spoken)), min_size=1, max_size=12)))
        words, at = [], 0.0
        for w in spoken:
            at += data.draw(st.sampled_from([0.0, 0.05, 0.6, 2.0]))
            words.append(SimpleNamespace(word=f" {w}", start=at, end=at + 0.3))
            at += 0.3
        cursor = data.draw(st.floats(0.05, at + 0.5))
        breaks = sorted(data.draw(st.sets(st.integers(1, len(words)))) | {len(words)})
        lines = [words[a:b] for a, b in zip([0, *breaks], breaks) if a < b]
        timed = data.draw(st.booleans())
        segments = [_segment("".join(w.word for w in line), line[0].start, line[-1].end, line if timed else None)
                    for line in lines]
        fallback = []

        got = _join(segments, saved + data.draw(st.sampled_from(["", "."])), cursor, lambda: fallback.append(1) or [])

        if fallback:
            assert got == []
            return
        heard, kept = "".join(s.text for s in segments), "".join(s.text for s in got)
        assert heard.endswith(kept)
        assert all(s.start < s.end and s.start >= cursor - 1e-9 for s in got)
        later = [line for line in lines if line[0].start > cursor + 1.0]
        assert kept.endswith("".join(w.word for line in later for w in line))
        if timed:
            assert all(w.start >= cursor - 1e-9 and w.end > cursor for s in got for w in s.words)
            assert kept.endswith("".join(w.word for w in words if w.start > cursor + 1.0))

    check()


def test_long_text_without_spaces_that_differs_is_given_up_quickly(monkeypatch):
    compared = []
    real = resume_seam._difference
    monkeypatch.setattr(resume_seam, "_difference", lambda a, b: compared.append(1) or real(a, b))
    saved = "".join(chr(0x4E00 + i) for i in range(400))
    heard = "".join(chr(0x5E00 + i) for i in range(900))
    assert _join([_segment(heard, 0.0, 72.0)], saved, 32.0, lambda: []) == []
    assert len(compared) < 10_000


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
    written, starts, runners, asked = [], [], [], []
    real_runner = t._whisper_runner

    def runner(*args, **kw):
        runners.append(real_runner(*args, **kw))
        return runners[-1]

    monkeypatch.setattr(t, "_whisper_runner", runner)
    monkeypatch.setattr(t, "_write_outputs", lambda base, segs, *a, **kw: written.append(list(segs)) or [])

    def cut(source, start, _folder):
        # Times of a cut made in a cut count from the start of the first one.
        starts.append(start if source == str(audio) else starts[-1] + start)
        path = tmp_path / f"slice{len(starts)}.wav"
        path.write_bytes(b"\0")
        return str(path)

    monkeypatch.setattr(t, "_slice_audio_from", cut)

    def run(saved, cursor, heard, during=None, stray=True, **settings):
        for name, value in settings.items():
            monkeypatch.setitem(t.config, name, value)

        class Model:
            def transcribe(self, _audio, **kw):
                asked.append((kw, runners[-1].language_offset))
                lines = [_segment(text, a - starts[-1], b - starts[-1]) for a, b, text in heard
                         if a >= starts[-1] - 1e-6]
                if stray and starts[-1] == cursor:
                    lines.insert(0, _segment("Thanks for watching.", 0.2, 2.0))
                found = iter(lines) if during is None else during(task, lines)
                return found, SimpleNamespace(language="en", language_probability=0.9, duration=60.0 - starts[-1])

        monkeypatch.setattr(t, "MODEL", Model())
        task = run.task = TranscriptionTask(str(audio))
        run.progress, run.lengths = [], []
        setattr(task, "audio_length_cb", run.lengths.append)
        with t._runtime_overrides_scope(task):
            fingerprint = cp.config_fingerprint(t.config)
            model = str(t.config.get("model", {}).get("name", "")) or str(t.config.get("whisper_model", ""))
        cp.write_checkpoint(str(audio), backend="faster_whisper", model_name=model, language="en",
                            language_probability=0.9, cfg_fingerprint=fingerprint, last_end_time=cursor,
                            segments=saved, checkpoint_time=time.time())
        assert t.resume_transcription(task, progress_cb=run.progress.append) is True
        return written[-1]

    run.starts, run.asked = starts, asked
    run.saved = lambda: cp.load_checkpoint(str(audio))
    run.saved_text = lambda: [s["text"] for s in run.saved()["segments"]]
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


def test_every_time_of_a_resume_is_on_the_clock_of_the_recording(resume):
    """The second reading starts at 40 s, the saved position is 50 s; nothing may count from the wrong one."""
    def stops(_task, lines):
        for line in lines:
            line.words = _words(line.text, line.start, (line.end - line.start) / len(line.text.split()))
            line._decode_window_end = 15.5  # Whisper had heard up to 55.5 s when it wrote the line
        yield from lines
        raise RuntimeError("decoder stopped")

    with pytest.raises(RuntimeError, match="decoder stopped"):
        resume(SAVED, 50.0, HEARD, stops, word_timestamps=True)
    saved = resume.saved()
    first, second = saved["segments"][2:]
    assert (second["start"], second["end"], second["words"][0]["start"]) == (53.5, 56.0, 53.5)
    assert first["words"][0]["start"] == first["start"] == pytest.approx(50.25)
    assert saved["last_end_time"] == 55.5
    assert resume.task._audio_end == 60.0
    assert resume.lengths == [20.0]
    assert resume.progress[-1] == 92  # of 99: 56 of 60 s
    assert resume.asked[0][1] == 40.0  # where the language check counts from


def test_a_loop_after_the_repeated_seconds_is_decoded_again(resume):
    loop = [(50.5 + i / 4, 50.75 + i / 4, "And so on.") for i in range(20)]
    got = resume(SAVED, 50.0, [*HEARD[:1], (47.0, 50.4, SAVED[1]["text"]), *loop, (55.5, 57.0, "The end.")],
                 loop_guard_repeats=3, condition_on_previous_text=True)
    assert max(resume.progress[:-1]) <= 95  # 57 of 60 s, before the final 100
    assert len(resume.starts) == 2 and resume.starts[1] > 50.0
    assert resume.asked[1][1] == resume.starts[1]
    assert resume.asked[1][0]["condition_on_previous_text"] is False
    assert got[-1]["text"] == "The end." and got[-1]["end"] == 57.0


def test_the_second_try_keeps_the_settings(resume):
    other = [(40.0, 47.0, "Nobody said this before today."), (47.0, 50.0, "Quite another sentence here.")]
    resume(SAVED, 50.0, other, stray=False)
    first, second = resume.asked
    assert (first[1], second[1]) == (40.0, 50.0)
    assert second[0].get("condition_on_previous_text") == first[0].get("condition_on_previous_text")


@pytest.mark.parametrize("saved,tail", [("气温为", s + "5度") for s in "−-＋－＄￥€﷼"] + [
    ("دمای امروز", " − ۵ درجه"), ("الحرارة", " ؜− ٥ درجات"), ("ราคา", "＋5"), ("Giá", " $ 5"),
    ("温度5", "°"), ("价格", " ％ 5"), ("现在", "°C"), ("می", "\u200cروم"), ("我说", "’tis"), ("他说‘好’", "然后")])
def test_seam_symbols(saved, tail):
    assert _join([_segment(saved + tail, 0, 6)], saved, 3)[0].text.strip() == tail.strip()


def test_seam_clock():
    assert resume_seam.overlap([dict(start=i, text="go") for i in (0, 2)], 7)[0] == 2
    line = _segment("go − ۵", 0, 4, _words("go − ۵", step=1))
    got = _join([line], "go", 1.2)[0]
    assert got.text.strip() == "− ۵" and got.words[0].start == 1.2
    assert _text(_join([_segment("30 %. more", 0, 3, _words("30 %. more", step=1))], "30%.", 1)) == "more"


@pytest.mark.parametrize("prefix,amount", [(" −", " 5"), (" ؜−", " ٥"), (" ＄", "５"), (" €", " ۵")])
def test_zero_length_sign_at_resume_cursor(prefix, amount):
    words = _words("price") + [SimpleNamespace(word=prefix, start=1., end=1.),
                               SimpleNamespace(word=amount, start=1., end=2.)]
    line = _segment("price" + prefix + amount, 0., 2., words)
    rest, = _join([line], "price", 1.)
    assert rest.text == prefix + amount
    assert rest.words == words[1:]


@pytest.mark.parametrize("saved,mark,at", [("30 €", " €", 1.), ("price", " −", .8), ("price", ".", 1.)])
def test_resume_does_not_move_an_old_mark_to_a_new_number(saved, mark, at):
    words = _words(saved.split()[0]) + [SimpleNamespace(word=mark, start=at, end=at),
                                      SimpleNamespace(word=" 5", start=1., end=2.)]
    line = _segment("".join(w.word for w in words), 0., 2., words)
    rest, = _join([line], saved, 1.)
    assert rest.text == " 5"
    assert rest.words == words[-1:]


@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("saved,sign,number,keep", [
    ("price", " −", " five", True), ("قیمت", " ﷼", "۵", True),
    ("30 €.", " €", " 5", False), ("价格", " ＄", "５", True)])
def test_zero_duration_prefix_across_resume_lines(saved, sign, number, keep, split):
    at = 5.8
    prior = _words(saved.split()[0])
    mark = SimpleNamespace(word=sign, start=at, end=at)
    amount = SimpleNamespace(word=number, start=at, end=7.)
    groups = [[*prior, mark], [amount]] if split else [[*prior, mark, amount]]
    lines = [_segment("".join(w.word for w in group), group[0].start, group[-1].end, group)
             for group in groups]
    rest, = _join(lines, saved, 10.8 - 5.)
    assert rest.text == (sign if keep else "") + number
    assert "".join(w.word for w in rest.words) == rest.text
    assert all(rest.start <= w.start <= w.end <= rest.end for w in rest.words)


@pytest.mark.parametrize("previous,mark,expected", [
    ("30 €.", " €.", " 5"), ("30€", " €", " € 5"), ("price", None, " 5")])
def test_resume_distinguishes_old_and_new_currency(previous, mark, expected):
    words = _words(previous.split()[0]) + [SimpleNamespace(word=mark, start=1., end=1.),
                                          SimpleNamespace(word=" 5", start=1., end=2.)]
    line = _segment("".join(w.word or "" for w in words), 0., 2., words)
    rest, = _join([line], previous, 1.)
    assert rest.text == expected
