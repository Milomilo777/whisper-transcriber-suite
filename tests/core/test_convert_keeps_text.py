"""Converting a subtitle loses and distorts nothing.

Each section pins one way in which ``core.convert`` used to lose or change
what a player shows: text after a blank line, the order of the cues, the
lines of a cue, drawings read as text, position codes and speaker names.
"""
from __future__ import annotations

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


def test_vtt_cue_still_ends_at_a_blank_line(tmp_path):
    body = ("WEBVTT\n\n00:01.000 --> 00:02.000\nshown\n\nNOTE hidden\n\nSTYLE\nalso hidden\n\n"
            "intro\n00:03.000 --> 00:04.000\nnext\n")
    assert _texts(tmp_path, "f.vtt", body) == ["shown", "next"]
