"""Property tests: a subtitle conversion keeps every line, in time order, once.

Cues with awkward lines, blank lines and shuffled start times are written as
SRT, WebVTT and ASS the way other programs write them and converted. Nothing
may get lost or change places, and converting the result again must give the
same file. The controls at the end put an old behaviour back and check that
the same runs notice it.
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st

from core import convert
from core.writers import get_writer
from core.writers.ass import escape_ass_text
from core.writers.base import escape_vtt_text

FORMATS = ("srt", "vtt", "ass")
_SETTINGS = settings(
    max_examples=200, deadline=None, derandomize=True, database=None, report_multiple_bugs=False,
)

_WORDS = ["a", "Yes.", "- No!", "1999", "۱۲", "سلام", "خوبی؟", "שלום", "你好", "♪", "{name}", "<oh>", "R&B", "&amp;",
          "C:\\new", "a < b", "m 0 0", "NOTE", "\u200f-", "e\u0301", "\U0001f600", "{\\path}", "\\", "12:30"]
_line = st.lists(st.sampled_from(_WORDS), min_size=1, max_size=3).map(" ".join)
# (start second, [(line, a blank line follows)])
_cue = st.tuples(st.integers(0, 9), st.lists(st.tuples(_line, st.booleans()), min_size=1, max_size=4))
_cues = st.lists(_cue, min_size=1, max_size=6)

_MARKUP = _WORDS + ["<i>", "</i>", "<<i>i>", "<", ">", "i>", "<br>", "<b", "<v Bob>", "<v.x Ann>", "</v>", "<c.red>", "&lt;", "&#10;",
                    "&nbsp;", "{\\an8}", "{\\an", "{", "}", "{\\p1}", "{\\p0}", "\\N", "\\n", "\\h", "\\{", "-->", "->",
                    "\ufeff", "\u200f", "\u2028", "\x1a", "7", "\t", "\n", "\n\n", "\n \n", "\r\n"]
_raw_cues = st.lists(
    st.tuples(st.integers(0, 9), st.lists(st.sampled_from(_MARKUP), min_size=1, max_size=9).map("".join)),
    min_size=1, max_size=5,
)


def _script(fmt: str, cues: list[tuple[int, str]]) -> str:
    """A subtitle file with *cues*, whose text is already in the form of *fmt*."""
    if fmt == "ass":
        return ("[Script Info]\n\n[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                + "".join(f"Dialogue: 0,0:00:0{at}.00,0:00:{at + 1:02d}.00,Default,,0,0,0,,{text}\n"
                          for at, text in cues))
    head = "WEBVTT\n\n" if fmt == "vtt" else ""
    return head + "".join(f"{number}\n00:00:0{at}.000 --> 00:00:{at + 1:02d}.000\n{text}\n\n"
                          for number, (at, text) in enumerate(cues, start=1))


def _write(fmt: str, cues: list[tuple[int, list[tuple[str, bool]]]]) -> str:
    texts = []
    for at, lines in cues:
        if fmt == "ass":
            text = "\\N".join(escape_ass_text(line) for line, _blank in lines)
        elif fmt == "vtt":  # a blank line ends a WebVTT cue
            text = "\n".join(escape_vtt_text(line) for line, _blank in lines)
        else:
            text = "\n".join(line + "\n" * blank for line, blank in lines)
        texts.append((at, text))
    return _script(fmt, texts)


def _read(fmt: str, body: str) -> list[dict]:
    """The cues of *body* as ``convert_file`` reads them."""
    if fmt == "ass":
        return convert._parse_ass(body, "x.ass", keep_lines=True)
    return convert._parse_cue_format(body, "x", vtt=fmt == "vtt", keep_lines=True)


def _check_text(cues, source: str, target: str) -> None:
    out = get_writer(target)(_read(source, _write(source, cues)), "")
    assert [(cue["start"], cue["end"], cue["text"]) for cue in _read(target, out)] == [
        (at, at + 1, "\n".join(line for line, _blank in lines))
        for at, lines in sorted(cues, key=lambda cue: cue[0])]


def _check_second_conversion(cues, source: str, target: str) -> None:
    first = get_writer(target)(_read(source, _script(source, cues)), "")
    assert get_writer(target)(_read(target, first), "") == first


@pytest.mark.parametrize("source", FORMATS)
@pytest.mark.parametrize("target", FORMATS)
@_SETTINGS
@given(cues=_cues)
def test_every_line_is_kept_in_time_order(target, source, cues):
    _check_text(cues, source, target)


def _check_counters(cues, counter: str, digits: str) -> None:
    """SRT cues counted by *counter* ("" = not at all), the next one right after the last line."""
    blocks = []
    for number, (at, lines) in enumerate(cues, start=1):
        written = counter.format(str(number).translate(str.maketrans("0123456789", digits)))
        text = "\n\n".join(line for line, _blank in lines) + ("\n\n" if counter else "\n")
        blocks.append((written and written + "\n") + f"00:00:0{at}.000 --> 00:00:{at + 1:02d}.000\n{text}")
    assert [cue["text"] for cue in convert._parse_cue_format("".join(blocks), "x")] == [
        " ".join(line for line, _blank in lines) for _at, lines in cues]


_COUNTERS = st.sampled_from(["", "{}", "{}.", "#{}", "{}.0", "\u202b{}\u202c", "Cue {}", "[{}]"])
_DIGITS = st.sampled_from(["0123456789", "\u06f0\u06f1\u06f2\u06f3\u06f4\u06f5\u06f6\u06f7\u06f8\u06f9",
                           "\u0660\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669"])


@_SETTINGS
@given(cues=_cues, counter=_COUNTERS, digits=_DIGITS)
def test_no_counter_becomes_text_and_no_number_is_lost(cues, counter, digits):
    _check_counters(cues, counter, digits)


# Not from WebVTT or ASS to SRT: there "<i>" can be text, and SRT cannot escape it.
@pytest.mark.parametrize("source, target", [
    ("srt", "srt"), ("srt", "vtt"), ("srt", "ass"), ("vtt", "vtt"), ("vtt", "ass"), ("ass", "vtt"), ("ass", "ass"),
])
@_SETTINGS
@given(cues=_raw_cues)
def test_a_second_conversion_changes_nothing(source, target, cues):
    _check_second_conversion(cues, source, target)


# ----------------------------------------------------------- controls

def _is_plain_number(self, last, _end, _timing_at):
    return convert._is_ascii_digits(self._lines[last])


@pytest.mark.parametrize("broken", [_is_plain_number, lambda *_args: False])
def test_the_counter_run_notices_a_broken_reader(monkeypatch, broken):
    monkeypatch.setattr(convert._SrtCounters, "_is_counter", broken)
    run = _SETTINGS(given(cues=_cues, counter=_COUNTERS, digits=_DIGITS)(_check_counters))
    with pytest.raises(AssertionError):
        run()


def _no_text_after_blank(_self, i, _timing_at):
    return [], i


@pytest.mark.parametrize("source, name, broken", [
    ("srt", "_SrtCounters.text_after_blank", _no_text_after_blank),
    ("srt", "_cue_counter", lambda _line: None),
    ("srt", "_in_time_order", lambda segments: segments),
    ("ass", "_in_time_order", lambda segments: sorted(segments, key=lambda s: (s["start"], s["text"]))),
    ("srt", "_SRT_OVERRIDE", re.compile(r"\{[^{}]*\}")),
    ("vtt", "_cue_lines", lambda text, keep_lines: " ".join(text.split())),
    ("ass", "_cue_lines", lambda text, keep_lines: " ".join(text.split())),
])
def test_the_text_run_notices_a_broken_reader(monkeypatch, source, name, broken):
    monkeypatch.setattr(f"core.convert.{name}", broken)
    run = _SETTINGS(given(cues=_cues)(lambda cues: _check_text(cues, source, "srt")))
    with pytest.raises(AssertionError):
        run()


def test_the_second_conversion_run_notices_a_single_pass(monkeypatch):
    def single_pass(text, *, vtt):
        return convert._SRT_TAG.sub("", convert._strip_srt_overrides(convert._BR_TAG.sub("\n", text)))

    monkeypatch.setattr(convert, "_strip_cue_tags", single_pass)
    run = _SETTINGS(given(cues=_raw_cues)(lambda cues: _check_second_conversion(cues, "srt", "srt")))
    with pytest.raises(AssertionError):
        run()
