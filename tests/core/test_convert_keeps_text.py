"""Converting a subtitle loses and distorts nothing.

Each section pins one way in which ``core.convert`` used to lose or change
what a player shows: text after a blank line, the order of the cues, the
lines of a cue, drawings read as text, position codes and speaker names.
"""
from __future__ import annotations

import pytest

from core import convert

BS = chr(92)


def _source(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8", newline="")
    return str(path)


def _texts(tmp_path, name: str, body: str) -> list[str]:
    return [s["text"] for s in convert.parse_to_segments(_source(tmp_path, name, body))]


def _converted(tmp_path, name: str, body: str, fmt: str) -> str:
    out = convert.convert_file(_source(tmp_path, name, body), fmt)
    with open(out, encoding="utf-8", newline="") as stream:
        return stream.read()


# ------------------------------------------------- a blank line inside an SRT cue

def test_srt_text_after_a_blank_line_is_kept(tmp_path):
    body = ("1\n00:00:01,000 --> 00:00:02,000\nFirst part\n\nsecond part\n   \nthird\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nNext\n\nدنباله\n\n")
    assert _texts(tmp_path, "a.srt", body) == ["First part second part third", "Next دنباله"]


def test_srt_text_that_begins_after_a_blank_line_is_kept(tmp_path):
    body = ("1\n00:00:01,000 --> 00:00:02,000\n\nlate\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\n\n"
            "3\n00:00:05,000 --> 00:00:06,000\nlast\n")
    assert _texts(tmp_path, "b.srt", body) == ["late", "last"]


def test_automatic_captions_in_srt_keep_their_first_words(tmp_path):
    # The upper of the two rolling lines is empty at the start and after a pause.
    body = ("1\n00:00:00,160 --> 00:00:02,149\n\r\nGood morning.\n\n"
            "2\n00:00:02,149 --> 00:00:02,159\nGood morning.\r\n \n\n"
            "3\n00:00:02,159 --> 00:00:03,669\nGood morning.\r\nToday we talk\n\n"
            "4\n00:00:03,669 --> 00:00:03,679\n\r\n \n\n"
            "5\n00:00:09,000 --> 00:00:10,000\n\r\nabout light.\n\n")
    segments = convert.parse_to_segments(_source(tmp_path, "auto.srt", body))
    assert [(s["start"], s["text"]) for s in convert.dedupe_rolling_captions(segments)] == [
        (0.16, "Good morning."), (2.159, "Today we talk"), (9.0, "about light.")]


def test_srt_with_a_blank_line_after_every_line_is_read(tmp_path):
    # "\r\r\n" line ends, left by a program that converted them twice.
    body = ("1\n00:00:01,000 --> 00:00:02,000\none\ntwo\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\n1999\n\n"
            "7\n00:00:05,000 --> 00:00:06,000\nlast\n").replace("\n", "\r\r\n")
    assert _texts(tmp_path, "c.srt", body) == ["one two", "1999", "last"]


def test_srt_cue_numbers_never_become_text(tmp_path):
    body = ("1\n00:00:01,000 --> 00:00:02,000\nA\n\nB\n"
            "2\n00:00:03,000 --> 00:00:04,000\nC\n\n"
            "\ufeff1\n00:00:05,000 --> 00:00:06,000\nD\n\n"
            "2\n00:00:07,000 --> broken\nlost\n\n"
            "3\n00:00:08,000 --> 00:00:09,000\nE\n\n4\n\x1a")
    assert _texts(tmp_path, "d.srt", body) == ["A B", "C", "D", "E"]


def test_srt_number_after_a_blank_line_is_text_unless_it_is_the_next_cue(tmp_path):
    body = ("1\n00:00:01,000 --> 00:00:02,000\nIn the year\n\n1999\n\n"
            "2\n00:00:03,000 --> 00:00:04,000\nCount\n\n10\n")
    assert _texts(tmp_path, "e.srt", body) == ["In the year 1999", "Count 10"]


def _clock(second: int) -> str:
    return f"00:00:0{second},000 --> 00:00:0{second},500"


def _counted(counters: list[str]) -> str:
    return "".join(f"{counter}\n{_clock(i)}\ntext {i}\n\n" for i, counter in enumerate(counters, start=1))


@pytest.mark.parametrize("counters", [
    ["\u06f1", "\u06f2", "\u06f3"], ["\u0661", "\u0662", "\u0663"], ["1", "2", "\uff13"],  # Persian, Arabic, full width
    ["1.", "2.", "3."], ["#1", "#2", "#3"], ["1.0", "2.0", "3.0"], ["Cue 1", "Cue 2", "Cue 3"],
    ["1", "\u202b2\u202c", "\u20683\u2069"], ["\ufeff1", " 2 ", "0003"], ["9", "10", "1"],
])
def test_srt_cue_numbers_in_any_writing_never_become_text(tmp_path, counters):
    assert _texts(tmp_path, "a.srt", _counted(counters)) == ["text 1", "text 2", "text 3"]
    # "\r\r\n" line ends: a blank line after every line.
    doubled = _counted(counters).replace("\n", "\r\r\n")
    assert _texts(tmp_path, "b.srt", doubled) == ["text 1", "text 2", "text 3"]


@pytest.mark.parametrize("identifiers", [["intro", "c2", "end"], ["a1-f", "b2-7", "c3-1"]])
def test_srt_word_identifiers_never_become_text(tmp_path, identifiers):
    assert _texts(tmp_path, "a.srt", _counted(identifiers)) == ["text 1", "text 2", "text 3"]


@pytest.mark.parametrize("body, expected", [
    # No cue numbers: a number is text, also when the next cue follows at once.
    (f"{_clock(1)}\nIn\n\n1984\n{_clock(2)}\nx\n", ["In 1984", "x"]),
    (f"{_clock(1)}\nIn\n\n1984\n{_clock(2)}\nor\n\n1986\n{_clock(3)}\nx\n6\n{_clock(4)}\ny\n",
     ["In 1984", "or 1986", "x 6", "y"]),
    (f"{_clock(1)}\nIn\n\n1984\n", ["In 1984"]),
    (f"{_clock(1)}\nIn\n\n1984\n{_clock(2)}\nand\n\n1985", ["In 1984", "and 1985"]),
    (f"{_clock(1)}\nx\n6\n{_clock(2)}\nIn\n\n1984\n{_clock(3)}\ny\n", ["x 6", "In 1984", "y"]),
    # The first number is missing, or one on the way.
    (f"{_clock(1)}\na\n\n2\n{_clock(2)}\nb\n\n3\n{_clock(3)}\nc\n", ["a", "b", "c"]),
    (f"1\n{_clock(1)}\na\n\n{_clock(2)}\nb\n\n3\n{_clock(3)}\nc\n", ["a", "b", "c"]),
    (f"1\n{_clock(1)}\na\n\nYes!\n{_clock(2)}\nb\n\n3\n{_clock(3)}\nc\n", ["a Yes!", "b", "c"]),
    # Written in another way than the cue numbers: text.
    (f"1\n{_clock(1)}\na\n\n10!\n{_clock(2)}\nb\n\n3 left\n", ["a 10!", "b 3 left"]),
    (f"1\n{_clock(1)}\na\n\n2 left\n\n", ["a 2 left"]),
    (f"1\n{_clock(1)}\na\n\n{'7' * 5000}\n{_clock(2)}\nb\n", ["a " + "7" * 5000, "b"]),
    # A file cut off after the number of the next cue.
    (f"\u06f1\n{_clock(1)}\na\n\n\u06f2\n", ["a"]),
    (f"1.\n{_clock(1)}\na\n\n2.", ["a"]),
    # Lines in the place of identifiers, but not for every cue.
    (f"{_clock(1)}\na\n\nb\n{_clock(2)}\nc\n\nd\n{_clock(3)}\ne\n", ["a b", "c d", "e"]),
])
def test_srt_line_before_a_timing_line_is_text_or_a_number(tmp_path, body, expected):
    assert _texts(tmp_path, "a.srt", body) == expected


def test_converted_srt_does_not_repeat_foreign_cue_numbers(tmp_path):
    body = _counted(["\u06f1", "\u06f2"])
    assert _converted(tmp_path, "a.srt", body, "srt") == _counted(["1", "2"]).rstrip("\n") + "\n"


def test_vtt_cue_still_ends_at_a_blank_line(tmp_path):
    body = ("WEBVTT\n\n00:01.000 --> 00:02.000\nshown\n\nNOTE hidden\n\nSTYLE\nalso hidden\n\n"
            "intro\n00:03.000 --> 00:04.000\nnext\n")
    assert _texts(tmp_path, "f.vtt", body) == ["shown", "next"]


# ------------------------------------------------- cues in time order

def _ass(*events: str) -> str:
    return ("[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "".join(f"Dialogue: {event}\n" for event in events))


def _line(start: int, text: str, name: str = "") -> str:
    return f"0,0:00:{start:02d}.00,0:00:{start + 1:02d}.00,Default,{name},0,0,0,,{text}"


def test_ass_lines_come_out_in_time_order(tmp_path):
    body = _ass(_line(1, "one"), _line(5, "five"), _line(3, "sign"), _line(3, "song"))
    assert _texts(tmp_path, "a.ass", body) == ["one", "sign", "song", "five"]
    assert _converted(tmp_path, "a.ass", body, "txt") == "one\nsign\nsong\nfive\n"


@pytest.mark.parametrize("name", ["a.srt", "a.vtt"])
def test_srt_and_vtt_cues_come_out_in_time_order(tmp_path, name):
    body = "".join(f"00:00:0{start}.000 --> 00:00:0{start + 1}.000\n{text}\n\n"
                   for start, text in ((1, "one"), (5, "five"), (3, "sign"), (3, "song")))
    if name.endswith("vtt"):
        body = "WEBVTT\n\n" + body
    assert _converted(tmp_path, name, body, "txt") == "one\nsign\nsong\nfive\n"
    assert _texts(tmp_path, name, body) == ["one", "five", "sign", "song"]  # captions: as in the file


# ------------------------------------------------- the lines of a cue

_TWO_LINES = {
    "a.srt": "1\n00:00:01,000 --> 00:00:02,000\n- <i>Hello</i>  there.\n- سلام!\n",
    "a.vtt": "WEBVTT\n\n00:01.000 --> 00:02.000\n- <i>Hello</i>  there.\n- سلام!\n",
    "a.ass": _ass(_line(1, "- {" + BS + "i1}Hello  there." + BS + "N- سلام!")),
}


@pytest.mark.parametrize("name", sorted(_TWO_LINES))
@pytest.mark.parametrize("fmt, line_break", [("srt", "\n"), ("vtt", "\n"), ("ass", BS + "N")])
def test_two_line_cue_keeps_its_lines(tmp_path, name, fmt, line_break):
    out = _converted(tmp_path, name, _TWO_LINES[name], fmt)
    assert f"- Hello there.{line_break}- سلام!\n" in out


@pytest.mark.parametrize("name", sorted(_TWO_LINES))
def test_two_line_cue_is_one_line_for_captions_and_line_formats(tmp_path, name):
    assert _texts(tmp_path, name, _TWO_LINES[name]) == ["- Hello there. - سلام!"]
    assert _converted(tmp_path, name, _TWO_LINES[name], "txt") == "- Hello there. - سلام!\n"


def test_line_breaks_written_as_tags_are_kept_and_empty_lines_dropped(tmp_path):
    body = ("1\n00:00:01,000 --> 00:00:02,000\none<br/>two\n<i>\nthree\n</i>\n\nfour\n")
    assert "\none\ntwo\nthree\nfour\n" in _converted(tmp_path, "a.srt", body, "vtt")
    body = "WEBVTT\n\n00:01.000 --> 00:02.000\none&#10;&#10;two\n&nbsp;\nthree\n"
    assert _converted(tmp_path, "a.vtt", body, "srt").endswith(",000\none\ntwo\nthree\n")
    body = "WEBVTT\n\n00:01.000 --> 00:02.000\nQuoi&nbsp;?\nnon\n"
    marked = "WEBVTT\n\n00:01.000 --> 00:02.000\na<br>\u200f<br>b\n"
    assert _converted(tmp_path, "c.vtt", marked, "srt").endswith(",000\na\nb\n")
    segments = convert.parse_to_segments(_source(tmp_path, "b.vtt", body), keep_lines=True)
    assert segments[0]["text"] == "Quoi\xa0?\nnon"


# ------------------------------------------------- ASS drawings

@pytest.mark.parametrize("text, expected", [
    ("{" + BS + "p1}m 0 0 l 100 0 100 50 0 50{" + BS + "p0}", []),
    ("{" + BS + "an7" + BS + "pos(5,5)" + BS + "p4}m 0 0 l 10 10", []),
    ("{" + BS + "p1}m 0 0{" + BS + "p0}Hello", ["Hello"]),
    ("سلام{" + BS + "p2}m 0 0" + BS + "N l 5 5{" + BS + "i1}b 1 1{" + BS + "r" + BS + "p0} دنیا", ["سلام دنیا"]),
    ("{" + BS + "p0" + BS + "p1}m 0 0{" + BS + "p}Hello", ["Hello"]),
    ("{" + BS + "pos(1,1)" + BS + "pbo5}m 0 0 text", ["m 0 0 text"]),
    ("{" + BS + "clip(m 0 0 l 9 9)}text {p1}too", ["text too"]),
])
def test_ass_drawings_give_no_text(tmp_path, text, expected):
    assert _texts(tmp_path, "a.ass", _ass(_line(1, text))) == expected


def test_ass_text_with_other_line_separators_is_whole(tmp_path):
    body = _ass(_line(1, "one\u2028two\x85three\x0bfour"), _line(2, "five"))
    assert _texts(tmp_path, "a.ass", body) == ["one two three four", "five"]
    assert _texts(tmp_path, "b.ass", body.replace("\n", "\r\n")) == ["one two three four", "five"]


# ------------------------------------------------- position and style codes in SRT

@pytest.mark.parametrize("text, expected", [
    (r"{\an8}Top line", "Top line"),
    (r"{\an8}<i>بالا</i>{\i0}", "بالا"),
    (r"{\pos(192,20)}{\fad(100,0)}{\a6}At {\b1}this{\b0} place{\r}", "At this place"),
    (r"{\an5\fs20\c&H00FFFF&\3c&HFF0000&}big{\fnArial Black}{\K20}", "big"),
    (r"{\an{\an8}8}nes<<i>i>ted", "nested"),
])
def test_srt_override_codes_are_removed(tmp_path, text, expected):
    body = f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n"
    assert _texts(tmp_path, "a.srt", body) == [expected]


@pytest.mark.parametrize("text, expected", [
    (r"{\p1}m 0 0 l 10 10{\p0}", []),
    (r"{\an7\pos(5,5)\p4}m 0 0 l 10 10", []),
    ("{\\p1}m 0 0\nl 5 5{\\i1}b 1 1{\\r\\p0}\nHello", ["Hello"]),
    (r"one{\p2}m 0 0{\p} two", ["one two"]),
    (r"{\p0}one {\pbo5}two {\pos(1,1)}three", ["one two three"]),
])
def test_srt_drawings_give_no_text(tmp_path, text, expected):
    body = f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n"
    assert _texts(tmp_path, "a.srt", body) == expected


@pytest.mark.parametrize("text", [
    "use {braces} here", "{an8} {} {i} {1}", r"{\path\new}", r"{\text{\sqrt 2}}", r"{\rm x}",
    r"{\alpha} {\beta} {\pi} {\cup}", r"C:\an8", r"{\}", r"{\an8 open", "<arghhh>",
])
def test_srt_ordinary_braces_and_backslashes_stay(tmp_path, text):
    body = f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n"
    assert _texts(tmp_path, "a.srt", body) == [text]


# ------------------------------------------------- WebVTT speakers

def _vtt(*payloads: str) -> str:
    return "WEBVTT\n\n" + "".join(
        f"00:0{i}.000 --> 00:0{i + 1}.000\n{payload}\n\n" for i, payload in enumerate(payloads))


def _voices(tmp_path, payload: str) -> tuple[str | None, str]:
    path = _source(tmp_path, "v.vtt", _vtt(payload))
    (segment,) = convert.parse_to_segments(path, keep_lines=True)
    return segment.get("speaker"), segment["text"]


@pytest.mark.parametrize("payload, speaker, text", [
    ("<v Mary>Hello", "Mary", "Hello"),
    ("<v.loud.first  Dr.  Tom &amp; Co>Hi<00:00:00.500><c> there</c></v>", "Dr. Tom & Co", "Hi there"),
    ("<v مریم>سلام\nخوبی؟</v>", "مریم", "سلام\nخوبی؟"),
    ("<v Mary>one\n<v Mary>two", "Mary", "one\ntwo"),
    ("- <v Ann>Hi</v>\n- ", "Ann", "- Hi\n-"),
    ("<v Mary></v><i><v Ann>Hi</i>", "Ann", "Hi"),
    ("- <v Bob>Hi", "Bob", "- Hi"),
    ("<v Bob>-", "Bob", "-"),
    ("<v>Hi", None, "Hi"),
    ("a <video> b", None, "a <video> b"),
])
def test_one_vtt_voice_is_the_speaker(tmp_path, payload, speaker, text):
    assert _voices(tmp_path, payload) == (speaker, text)


@pytest.mark.parametrize("payload, text", [
    ("<v Bob>Hi &amp; bye\n<v Ann>second", "Bob: Hi & bye\nAnn: second"),
    ("- <v Bob>Hi</v> <v.x Ann>Yo</v>\n<v Ann>more</v>\n<v Bob>end", "- Bob: Hi\nAnn: Yo\nmore\nBob: end"),
    ("- <v Bob>Hi\n– <v Ann>...", "- Bob: Hi\n– Ann: ..."),
    ("<v Bob>a</v>\n(narrator)\n<v Bob>b\n<v Ann>c", "Bob: a\n(narrator)\nBob: b\nAnn: c"),
    ("[music]\n<v سارا>سلام", "[music]\nسارا: سلام"),
    ("- <v Ann>Where is he?</v>\n- Not here.", "- Ann: Where is he?\n- Not here."),
    ("<v Mary>Hi</v>\n[door]", "Mary: Hi\n[door]"),
    ("<v Bob>\nHi</v>\n[door]\n<v A&lt;B><i>Yo</i>", "Bob: Hi\n[door]\nA<B: Yo"),
])
def test_several_vtt_voices_are_named_in_the_text(tmp_path, payload, text):
    assert _voices(tmp_path, payload) == (None, text)


def test_vtt_voices_reach_every_target(tmp_path):
    body = _vtt("<v Mary>Hello\nyou", "<v Bob>Hi\n<v Ann>second")
    assert _converted(tmp_path, "v.vtt", body, "txt") == "Mary: Hello you\nBob: Hi Ann: second\n"
    assert "\nMary: Hello\nyou\n" in _converted(tmp_path, "v.vtt", body, "srt")
    assert ",Mary,0,0,0,,Hello" + BS + "Nyou\n" in _converted(tmp_path, "v.vtt", body, "ass")


def test_caption_text_stays_without_the_vtt_voice(tmp_path):
    segments = convert.parse_to_segments(_source(tmp_path, "v.vtt", _vtt("<v Mary>Hello", "<v A>x <v B>y")))
    assert [(s["text"], s.get("speaker")) for s in segments] == [("Hello", None), ("x y", None)]
