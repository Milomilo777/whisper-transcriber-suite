"""A cue with an unreadable timing line must not swallow the cues after it.

``core.convert._parse_cue_format`` skips a ``-->`` line it cannot read and
its payload, but in a compact SRT (cue number / text lines with no blank
separator between cues) the payload runs to the NEXT TIMING LINE, not to
the next blank line. Stopping only at a blank line dropped every following
valid cue in the file.
"""
from core import convert


COMPACT_SRT_BAD_TIMING = (
    "garbage --> here\n"
    "00:00:01,000 --> 00:00:02,000\n"
    "hello\n"
    "00:00:03,000 --> 00:00:04,000\n"
    "world\n"
)


def test_unreadable_timing_line_does_not_swallow_following_cues():
    segments = convert._parse_cue_format(COMPACT_SRT_BAD_TIMING, "compact.srt")
    assert [s["text"] for s in segments] == ["hello", "world"]


def test_unreadable_timing_line_still_skips_its_own_payload():
    # The malformed cue's payload ("stray text") belongs to the unreadable
    # cue and stays skipped; only the readable cues survive.
    text = (
        "garbage --> here\n"
        "stray text\n"
        "00:00:01,000 --> 00:00:02,000\n"
        "hello\n"
    )
    segments = convert._parse_cue_format(text, "compact.srt")
    assert [s["text"] for s in segments] == ["hello"]


def test_unreadable_timing_line_with_blank_lines_unchanged():
    # The blank-separated shape keeps working exactly as before.
    text = "garbage --> here\n\n00:00:01,000 --> 00:00:02,000\nhello\n"
    segments = convert._parse_cue_format(text, "compact.srt")
    assert [s["text"] for s in segments] == ["hello"]


def test_compact_damage_skips_only_the_broken_cue():
    for vtt in (False, True):
        for bad in ("00:00:03.000 --> 00:0X:04.000",
                    "00:00:XX.000 --> 00:00:04.000", "00:00:03.000 --> 00:00:04.XXX", "۰۰:۰۰:۰۳,۰۰۰ --> ۰۰:۰۰:۰?.۰۰۰"):
            speech = "می‌روم --> 00:00:04.000\n00:00:XX.000 --> 00:00:04.000 today\n中文"
            text = (f"00:00:01.000 --> 00:00:02.000\n{speech}\n{bad}\nSecond\n"
                    "00:00:07.000 --> 00:00:08.000\nThird")
            with convert.track_skipped_entries() as skipped:
                rows = convert._parse_cue_format(text, "compact", vtt=vtt, keep_lines=True)
            assert skipped.count == 1
            assert [r["text"] for r in rows] == [speech, "Third"]


def test_compact_damage_keeps_speech_and_excludes_matching_counter():
    for line, expected in (("2", "First"), ("2026", "First\n2026"),
                           ("00:00:03.000 --> 00:00:04.0XX today", "First\n00:00:03.000 --> 00:00:04.0XX today")):
        text = (f"1\n00:00:01.000 --> 00:00:02.000\nFirst\n{line}\n"
                "00:00:XX.000 --> 00:00:04.000\nSecond\n3\n00:00:07.000 --> 00:00:08.000\nThird")
        rows = convert._parse_cue_format(text, "compact.srt", keep_lines=True)
        assert [r["text"] for r in rows] == [expected, "Third"]
