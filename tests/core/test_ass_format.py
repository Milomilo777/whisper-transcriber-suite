"""Tests for the ASS/SSA writer and parser.

ASS is what video editors, karaoke tools and libass consume, so the
output has to be structurally correct — a subtly wrong timestamp or an
unescaped brace makes a player drop the line silently rather than
complain.
"""
from __future__ import annotations

import pytest

from core import convert
from core.writers import WRITERS, ass, get_writer, supported_formats


SEGMENTS = [
    {
        "start": 1.0, "end": 3.5, "text": "Hello world", "speaker": "SPEAKER_00",
        "words": [
            {"word": "Hello", "start": 1.0, "end": 1.6},
            {"word": "world", "start": 1.8, "end": 3.5},
        ],
    },
    {"start": 4.0, "end": 5.25, "text": "Second cue, with a comma"},
]


# ------------------------------------------------------------- registration


def test_ass_is_a_registered_writer():
    assert "ass" in WRITERS
    assert "ass" in supported_formats()


def test_ass_is_a_parseable_input_format():
    assert "ass" in convert.PARSE_FORMATS


def test_ass_is_offered_as_a_conversion_target():
    assert "ass" in convert.CONVERT_TARGETS
    assert convert.output_extension_for("ass") == "ass"


# ------------------------------------------------------------- timestamps


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (0.0, "0:00:00.00"),
        (1.0, "0:00:01.00"),
        (61.5, "0:01:01.50"),
        (3661.25, "1:01:01.25"),
        (59.996, "0:01:00.00"),      # carry, never "0:00:60.00"
        (-5.0, "0:00:00.00"),        # negative clamps
        (float("nan"), "0:00:00.00"),
        (float("inf"), "0:00:00.00"),
        (None, "0:00:00.00"),
    ],
)
def test_ass_timestamp_formatting(seconds, expected):
    assert ass.fmt_ass_time(seconds) == expected


def test_ass_uses_a_single_hour_digit_and_centiseconds():
    """SRT's 'HH:MM:SS,mmm' here makes players mis-time or drop the line."""
    stamp = ass.fmt_ass_time(1.0)
    hours, _, rest = stamp.partition(":")
    assert len(hours) == 1
    assert "," not in stamp
    assert len(rest.split(".")[-1]) == 2


def test_hours_beyond_nine_are_written_in_full():
    # libass, ffmpeg and Aegisub read the hour as an integer of any width;
    # clamping to 9 put every cue past ten hours at the wrong time.
    assert ass.fmt_ass_time(11 * 3600) == "11:00:00.00"


# ---------------------------------------------------------------- escaping


def test_braces_are_escaped():
    """An unescaped '{' opens an override block and eats the rest."""
    out = ass.escape_ass_text("a {styled} word")
    assert "\\{" in out and "\\}" in out


def test_newlines_become_the_ass_line_break():
    assert ass.escape_ass_text("one\ntwo") == "one\\Ntwo"
    assert ass.escape_ass_text("one\r\ntwo") == "one\\Ntwo"


def test_backslashes_are_escaped():
    assert ass.escape_ass_text("a\\b") == "a\\\\b"


def test_escaping_empty_input():
    assert ass.escape_ass_text("") == ""
    assert ass.escape_ass_text(None) == ""  # type: ignore[arg-type]


# ------------------------------------------------------------------ writing


def test_script_has_the_three_required_sections():
    out = get_writer("ass")(SEGMENTS, "audio.wav")
    assert "[Script Info]" in out
    assert "[V4+ Styles]" in out
    assert "[Events]" in out
    assert "ScriptType: v4.00+" in out


def test_events_section_declares_its_column_order():
    out = get_writer("ass")(SEGMENTS, "")
    events = out.split("[Events]", 1)[1]
    assert events.lstrip().startswith("Format:")


def test_each_segment_becomes_one_dialogue_line():
    out = get_writer("ass")(SEGMENTS, "")
    assert len([ln for ln in out.splitlines() if ln.startswith("Dialogue:")]) == 2


def test_speaker_goes_in_the_name_field_not_the_text():
    """ASS has an actor column; prefixing the text would make every
    downstream tool parse the label back out of the subtitle."""
    out = get_writer("ass")(SEGMENTS, "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    fields = line.split(",", 9)
    assert fields[4] == "SPEAKER_00"
    assert "SPEAKER_00:" not in fields[9]


def test_a_comma_in_a_speaker_label_cannot_shift_the_fields():
    out = get_writer("ass")([{"start": 0, "end": 1, "text": "x",
                             "speaker": "Smith, John"}], "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    assert len(line.split(",", 9)) == 10
    assert "Smith; John" in line


def test_commas_in_the_text_survive():
    """Text is the last field, so its commas are literal."""
    out = get_writer("ass")(SEGMENTS, "")
    assert "Second cue, with a comma" in out


def test_word_timings_become_karaoke_tags():
    """The point of ASS here: word-level data previously only reached VTT."""
    out = get_writer("ass")(SEGMENTS, "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    assert "{\\k" in line
    assert line.count("{\\k") == 2


def test_karaoke_durations_are_relative_centiseconds():
    """'Hello' 1.0-1.6s = 60cs; 'world' 1.6-3.5s incl. the 0.2s pause = 190cs."""
    out = get_writer("ass")(SEGMENTS, "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    assert "{\\k60}Hello" in line
    assert "{\\k190}world" in line


def test_karaoke_durations_sum_to_the_cue_length():
    """Otherwise the highlight drifts away from the voice."""
    import re

    seg = SEGMENTS[0]
    out = get_writer("ass")([seg], "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    total_cs = sum(int(v) for v in re.findall(r"\{\\k(\d+)\}", line))
    expected = int(round((seg["end"] - seg["start"]) * 100))
    assert abs(total_cs - expected) <= 1


def test_segment_without_words_writes_plain_text():
    out = get_writer("ass")([{"start": 0, "end": 1, "text": "plain"}], "")
    line = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")][0]
    assert line.endswith("plain")
    assert "{\\k" not in line


def test_empty_and_malformed_input_do_not_raise():
    assert "[Events]" in get_writer("ass")([], "")
    out = get_writer("ass")(
        [{"start": "bad", "end": None, "text": "kept"},
         "not a dict",  # type: ignore[list-item]
         {"start": 5, "end": 1, "text": "reversed"}],
        "",
    )
    assert "kept" in out and "reversed" in out


def test_blank_segments_are_skipped():
    out = get_writer("ass")([{"start": 0, "end": 1, "text": "   "}], "")
    assert not [ln for ln in out.splitlines() if ln.startswith("Dialogue:")]


# ------------------------------------------------------------------ parsing


def _write(tmp_path, name, body):
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return str(p)


def test_round_trip_preserves_timings_text_and_speaker(tmp_path):
    path = _write(tmp_path, "t.ass", get_writer("ass")(SEGMENTS, ""))
    back = convert.parse_to_segments(path)
    assert len(back) == 2
    assert back[0]["start"] == pytest.approx(1.0)
    assert back[0]["end"] == pytest.approx(3.5)
    assert back[0]["speaker"] == "SPEAKER_00"
    assert back[0]["text"] == "Hello world"
    assert back[1]["text"] == "Second cue, with a comma"


def test_karaoke_tags_are_stripped_on_parse(tmp_path):
    path = _write(tmp_path, "t.ass", get_writer("ass")(SEGMENTS, ""))
    back = convert.parse_to_segments(path)
    assert "\\k" not in back[0]["text"]
    assert "{" not in back[0]["text"]


def test_parses_legacy_ssa_column_order(tmp_path):
    """SSA v4 leads with 'Marked', ASS with 'Layer' — reading the file's
    own Format header is what keeps both working."""
    body = (
        "[Script Info]\nScriptType: v4.00\n\n"
        "[Events]\n"
        "Format: Marked, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        "Dialogue: Marked=0,0:00:02.00,0:00:04.00,Default,Bob,0000,0000,0000,,"
        "Legacy line\n"
    )
    back = convert.parse_to_segments(_write(tmp_path, "t.ssa", body))
    assert len(back) == 1
    assert back[0]["start"] == pytest.approx(2.0)
    assert back[0]["text"] == "Legacy line"
    assert back[0]["speaker"] == "Bob"


def test_format_line_with_trailing_comma_still_parses(tmp_path):
    """A trailing comma on the Format line (a common hand-edit typo) made
    the declared field list one entry too long, so every Dialogue row came
    up short in the comma split and the whole file parsed to zero cues."""
    body = (
        "[Script Info]\nTitle: t\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text,\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,Spk,0,0,0,,hello\n"
    )
    back = convert.parse_to_segments(_write(tmp_path, "t.ass", body))
    assert [s["text"] for s in back] == ["hello"]
    assert back[0]["speaker"] == "Spk"


def test_comment_lines_are_not_subtitles(tmp_path):
    body = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        "Comment: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,editor note\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,real line\n"
    )
    back = convert.parse_to_segments(_write(tmp_path, "t.ass", body))
    assert [s["text"] for s in back] == ["real line"]


def test_styling_overrides_are_stripped(tmp_path):
    body = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,"
        "{\\an8\\i1}styled{\\r} text\\Nsecond line\n"
    )
    back = convert.parse_to_segments(_write(tmp_path, "t.ass", body))
    assert back[0]["text"] == "styled text second line"


def test_detected_by_content_when_the_extension_is_unknown(tmp_path):
    """An ASS file starts with '[', which the JSON sniff would claim."""
    path = _write(tmp_path, "subs.dat", get_writer("ass")(SEGMENTS, ""))
    back = convert.parse_to_segments(path)
    assert len(back) == 2


def test_a_json_transcript_is_still_detected_as_json(tmp_path):
    """Guard the ordering change: JSON must not be captured by the ASS sniff."""
    path = _write(tmp_path, "t.json",
                  '[{"start": 0, "end": 1, "text": "json wins"}]')
    back = convert.parse_to_segments(path)
    assert back[0]["text"] == "json wins"


def test_dialogue_outside_an_events_section_is_ignored(tmp_path):
    body = (
        "[Script Info]\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,not an event\n"
    )
    assert convert.parse_to_segments(_write(tmp_path, "t.ass", body)) == []


def test_unparseable_timestamps_are_skipped_not_fatal(tmp_path):
    body = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        "Dialogue: 0,NOPE,0:00:02.00,Default,,0,0,0,,bad\n"
        "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,good\n"
    )
    back = convert.parse_to_segments(_write(tmp_path, "t.ass", body))
    assert [s["text"] for s in back] == ["good"]


def test_convert_srt_to_ass(tmp_path):
    srt = "1\n00:00:01,000 --> 00:00:02,500\nfrom srt\n\n"
    src = _write(tmp_path, "in.srt", srt)
    out = convert.convert_file(src, "ass")
    assert out.endswith(".ass")
    body = open(out, encoding="utf-8").read()
    assert "[Script Info]" in body
    assert "from srt" in body


def test_convert_ass_to_srt(tmp_path):
    src = _write(tmp_path, "in.ass", get_writer("ass")(SEGMENTS, ""))
    out = convert.convert_file(src, "srt")
    body = open(out, encoding="utf-8").read()
    assert "-->" in body
    assert "Hello world" in body



def _assert_karaoke_inside_dialogue(segment):
    import copy
    import re

    before = copy.deepcopy(segment)
    text = get_writer("ass")([segment], "")
    line = next(line for line in text.splitlines() if line.startswith("Dialogue:"))
    fields = line.split(",", 9)

    def ticks(clock):
        hour, minute, rest = clock.split(":")
        second, cs = rest.split(".")
        return ((int(hour) * 60 + int(minute)) * 60 + int(second)) * 100 + int(cs)

    durations = [int(value) for value in re.findall(r"\{\\k(\d+)\}", fields[9])]
    assert len(durations) == len(segment["words"])
    assert sum(durations) <= ticks(fields[2]) - ticks(fields[1])
    assert re.sub(r"\{\\k\d+\}", "", fields[9]) == segment["text"]
    assert segment == before


def test_zero_duration_leading_word_does_not_extend_actual_gpu_cue():
    # Sanitized times from a real 600-second decode; the leading word is empty in time.
    _assert_karaoke_inside_dialogue({
        "start": 598.24, "end": 598.34, "text": "a b",
        "words": [{"word": "a", "start": 598.24, "end": 598.24},
                  {"word": "b", "start": 598.24, "end": 598.34}],
    })


def test_extreme_negative_word_clocks_stay_inside_dialogue():
    _assert_karaoke_inside_dialogue({
        "start": 1.0,
        "end": 2.0,
        "text": "first second",
        "words": [
            {"word": "first", "start": -1e308, "end": -1e308},
            {"word": "second", "start": 1.25, "end": 2.0},
        ],
    })


@pytest.mark.parametrize("offset", [0, 12.004, 598.24])
@pytest.mark.parametrize("count", [2, 3, 100])
@pytest.mark.parametrize("duration", [.018, .03, 1.0])
def test_karaoke_rounding_retains_every_word_inside_serialized_cue(offset, count, duration):
    words = [{"word": f"w{i}", "start": offset + duration * i / count,
              "end": offset + duration * (i + 1) / count} for i in range(count)]
    _assert_karaoke_inside_dialogue({
        "start": offset, "end": offset + duration,
        "text": " ".join(word["word"] for word in words), "words": words,
    })


def test_karaoke_words_clipped_at_fractional_media_eof_keep_text():
    from core.transcriber import _segments_for_writer

    words = [{"word": letter, "start": .006 * i, "end": .006 * (i + 1)}
             for i, letter in enumerate("abc")]
    segment = {"start": 0, "end": .018, "text": "a b c", "words": words}
    bounded = _segments_for_writer([segment], .018, "ass")
    _assert_karaoke_inside_dialogue(bounded[0])


def test_overlapping_word_intervals_do_not_accumulate_beyond_cue():
    _assert_karaoke_inside_dialogue({
        "start": 0, "end": 1, "text": "a b",
        "words": [{"word": "a", "start": 0, "end": .8},
                  {"word": "b", "start": .2, "end": 1}],
    })


@pytest.mark.parametrize("start,end", [(0., 0.), (1., 1.), (1., 1.004), (1.005, 1.005)])
@pytest.mark.parametrize("karaoke", [False, True])
def test_subcentisecond_dialogue_retains_visible_duration(start, end, karaoke):
    import re
    seg = {"start": start, "end": end, "text": "short"}
    if karaoke:
        seg["words"] = [{"start": start, "end": end, "word": "short"}]
    rendered = ass.write([seg])
    line = next(line for line in rendered.splitlines() if line.startswith("Dialogue:"))
    fields = line.split(",", 9)
    def ticks(value):
        h, m, seconds = value.split(":")
        return round((int(h) * 3600 + int(m) * 60 + float(seconds)) * 100)
    duration = ticks(fields[2]) - ticks(fields[1])
    assert duration >= 1, line
    assert "short" in fields[9]
    if karaoke:
        assert sum(map(int, re.findall(r"\\k(\d+)", fields[9]))) == duration


@pytest.mark.parametrize("segment", [
    {"start": 2., "text": "missing"},
    {"start": -2., "end": -1., "text": "negative"},
    {"start": 2., "end": 1., "text": "reversed"},
    {"start": 1e308, "end": 1e308, "text": "extreme"},
])
def test_ass_heals_invalid_display_interval_without_mutating_input(segment):
    from copy import deepcopy
    before = deepcopy(segment)
    line = next(row for row in ass.write([segment]).splitlines() if row.startswith("Dialogue:"))
    fields = line.split(",", 9)
    assert fields[1] != fields[2]
    assert segment["text"] in fields[9]
    assert segment == before

def test_exact_frame_end_only():
    frame = 27 * 1001 / 24000
    for end, stamp in [(frame, "1.12"), (frame - 1e-9, "1.13"), (frame + 1e-9, "1.13")]:
        line = ass.write([dict(start=0.016, end=end, text="last")], video_fps=24000 / 1001)
        assert f",0:00:00.02,0:00:0{stamp}," in line

def test_frame_floor_preserves_start_and_exact_centiseconds():
    frame = 27 * 1001 / 24000
    assert ",0:00:01.12,0:00:01.13," in ass.write([dict(start=1.12, end=frame, text="短")])
    assert ",0:00:00.00,0:01:10.07," in ass.write([dict(start=0, end=70.07, text="سلام")])
    assert ",0:00:00.13,0:00:01.13," in ass.write([dict(start=frame - 1, text="last")])
