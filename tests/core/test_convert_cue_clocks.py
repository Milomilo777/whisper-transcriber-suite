"""Cue boundaries and clocks in edited subtitles."""
import pytest

from core import convert


@pytest.mark.parametrize("lead", ["", "Meeting\n", "می‌روم\n۲۰۲۶\n", "Meeting\n2026\n"])
def test_schedule_stays_in_srt_dialogue(lead):
    body = lead + "10:30 --> 11:00\nRoom B"
    text = f"1\n00:00:01,500 --> 00:00:03,875\n{body}\n\n2\n00:05 --> 00:07\nEND"
    cues = convert._parse_cue_format(text, "a.srt", keep_lines=True)
    assert cues == [{"start": 1.5, "end": 3.875, "text": body},
                    {"start": 5, "end": 7, "text": "END"}]


@pytest.mark.parametrize("first,lead,vtt", [
    ("1\n", "2\n", False), ("۱.\n", "۲.\n", False), ("", "\n", False), ("", "", True),
])
def test_hourless_cue_boundary(first, lead, vtt):
    text = f"{first}00:01 --> 00:02\n你好\n{lead}00:03 --> 00:04\nNext"
    cues = convert._parse_cue_format(text, "a", vtt=vtt)
    assert [cue["text"] for cue in cues] == ["你好", "Next"]


@pytest.mark.parametrize("space", [" ", "\t", "\u00a0"])
def test_vtt_only_empty_line_ends_cue(space):
    text = f"WEBVTT\n\n00:01 --> 00:03\nمی‌روم\n{space}\n你好\n\nNOTE hidden\n"
    cues = convert._parse_cue_format(text, "a.vtt", vtt=True, keep_lines=True)
    assert [cue["text"] for cue in cues] == ["می‌روم\n你好"]


@pytest.mark.parametrize("start,end", [
    ("۰۰:۰۰:۰۱،۵", "٠٠:٠٠:٠٣،٨٧٥"),
    ("00：00：01，500", "00：00：03．875"),
    ("00:00:01．500", "00:00:03，875"),
    ("00:00:01,500", "00:00:03،875"),
])
def test_localized_clock_fields_only(start, end):
    body = "می‌روم ۱۲،۳ 你好：４，５．٦"
    text = f"{start} --> {end}\n{body}\n\n00:05 --> 00:07\nEND"
    with convert.track_skipped_entries() as skipped:
        cues = convert._parse_cue_format(text, "a.srt")
    assert cues[0] == {"start": 1.5, "end": 3.875, "text": body}
    assert skipped.count == 0


def test_compact_payload_is_not_a_counter():
    text = ("00:00:00 --> 00:00:01\nRoom 1\n00:00:02 --> 00:00:03\n"
            "Room 2\n10:30 --> 11:00\nB")
    cues = convert._parse_cue_format(text, "a.srt")
    assert [cue["text"] for cue in cues] == ["Room 1", "Room 2 10:30 --> 11:00 B"]


def test_schedule_after_internal_blank():
    text = ("1\n00:00:01 --> 00:00:02\nA\n\nMeeting\n10:30 --> 11:00\nRoom B\n"
            "2\n00:03 --> 00:04\nNext")
    cues = convert._parse_cue_format(text, "a.srt")
    assert [cue["text"] for cue in cues] == ["A Meeting 10:30 --> 11:00 Room B", "Next"]


def test_spoken_year_is_not_a_counter():
    text = ("1\n00:00:00 --> 00:00:01\n2025\n00:00:02 --> 00:00:03\n"
            "2026\n10:30 --> 11:00\nB")
    cues = convert._parse_cue_format(text, "a.srt")
    assert [cue["text"] for cue in cues] == ["2025", "2026 10:30 --> 11:00 B"]


def test_separated_counter_can_skip_numbers():
    text = "1\n00:01 --> 00:02\nA\n\n3\n00:03 --> 00:04\nC"
    assert [c["text"] for c in convert._parse_cue_format(text, "a.srt")] == ["A", "C"]


@pytest.mark.parametrize("after", ["\nmore", "", "\n00:04 --> 00:05\nNext"])
def test_spoken_note_after_spaces(after):
    text = "WEBVTT\n\n00:01 --> 00:03\nHello\n   \nNOTE سلام‌دنیا" + after
    cues = convert._parse_cue_format(text, "a.vtt", vtt=True)
    assert cues[0]["text"] == "Hello NOTE سلام‌دنیا" + (" more" if after == "\nmore" else "")


def test_long_whitespace_run(monkeypatch):
    calls = 0
    original = convert._vtt_block_follows

    def counted(lines, at, timing_at):
        nonlocal calls
        calls += 1
        return original(lines, at, timing_at)

    monkeypatch.setattr(convert, "_vtt_block_follows", counted)
    text = "WEBVTT\n\n00:01 --> 00:03\nHello\n" + " \n" * 500 + "你好"
    assert convert._parse_cue_format(text, "a.vtt", vtt=True)[0]["text"] == "Hello 你好"
    assert calls <= 1


@pytest.mark.parametrize("end", ["0X٫000", "02٫X00"])
def test_damaged_arabic_decimal_clock(end):
    text = f"1\n00:00:00٫000 --> 00:00:01٫500\nمرحبا\n2\n00:00:01٫500 --> 00:00:{end}\nWorld"
    with convert.track_skipped_entries() as skipped:
        cues = convert._parse_cue_format(text, "a.srt")
    assert cues == [{"start": 0, "end": 1.5, "text": "مرحبا"}]
    assert skipped.count == 1


@pytest.mark.parametrize("word", ["NOTE می‌روم", "再见"])
@pytest.mark.parametrize("lead", ["", "   \n   \n"])
def test_last_spoken_line_between_spaces(word, lead):
    text = f"WEBVTT\n\n{lead}00:01 --> 00:03\nHello\n   \n{word}\n   \n00:04 --> 00:05\nNext"
    cues = convert._parse_cue_format(text, "a.vtt", vtt=True)
    assert [c["text"] for c in cues] == ["Hello " + word, "Next"]


@pytest.mark.parametrize("first,second", [("1", "2"), ("۱.", "۲.")])
def test_compact_counters(first, second):
    text = (f"{first}\n00:00:00,000 --> 00:00:01,500\nمی‌روم\n{second}\n"
            "00:00:02,000 --> 00:00:03,500\n中文\n2026\n00:00:04,000 --> 00:00:05,500\nEnd")
    rows = convert._parse_cue_format(text, "a.srt")
    assert [r["text"] for r in rows] == ["می‌روم", "中文 2026", "End"]


@pytest.mark.parametrize("end", ["00:03.0XX", "۰۰:۰۳٫X۰۰"])
def test_short_fraction_damage(end):
    text = f"00:00.000 --> 00:01.500\nمی‌روم\n00:02.000 --> {end}\nBad\n00:04.000 --> 00:05.500\n中文"
    with convert.track_skipped_entries() as skipped:
        rows = convert._parse_cue_format(text, "a.srt")
    assert skipped.count == 1
    assert [r["text"] for r in rows] == ["می‌روم", "中文"]


def test_counter_gap():
    text = "".join(f"{n}\n00:00:0{n},000 --> 00:00:0{n},500\nline {n}\n" for n in (1, 3, 4, 5))
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == [
        "line 1", "line 3", "line 4", "line 5"]


def test_counters_out_of_order():
    text = "".join(f"{n}\n00:00:0{t},000 --> 00:00:0{t},500\nline {n}\n" for t, n in ((4, 52), (1, 16), (2, 3100)))
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == ["line 52", "line 16", "line 3100"]
    spoken = text.replace("16\n00", "x\n00").replace("3100\n00", "9\n00")  # not every cue is counted
    assert [r["text"] for r in convert._parse_cue_format(spoken, "a.srt")][1] == "line 16 9"


def test_spoken_years_before_full_clocks():
    text = ("1\n00:00:00,000 --> 00:00:01,000\nمی‌روم\n۲۰۲۵\n"
            "00:00:02,000 --> 00:00:03,000\n中文\n۲۰۲۶\n00:00:04,000 --> 00:00:05,000\nEnd")
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == [
        "می‌روم ۲۰۲۵", "中文 ۲۰۲۶", "End"]


@pytest.mark.parametrize("numbers", [("1", "7", "8"), ("۹", "۱۰", "۱")])
def test_compact_short_clocks_with_renumbered_cues(numbers):
    text = "".join(f"{n}\n00:0{i},000 --> 00:0{i},500\n{word}\n"
                   for i, (n, word) in enumerate(zip(numbers, ("می‌روم", "中文", "End"))))
    rows = convert._parse_cue_format(text, "a.srt", keep_lines=True)
    assert [r["text"] for r in rows] == ["می‌روم", "中文", "End"]


def test_compact_short_clocks_keep_spoken_numbers():
    text = ("1\n00:00,000 --> 00:01,000\nمی‌روم\n۲۰۲۵\n"
            "00:02,000 --> 00:03,000\n7\n00:04,000 --> 00:05,000\nEnd")
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == [
        "می‌روم ۲۰۲۵", "7", "End"]


@pytest.mark.parametrize("number", ["911", "۹۱۱"])
def test_short_clock_keeps_unconfirmed_number(number):
    text = f"1\n00:00,000 --> 00:01,000\nCall\n{number}\n00:02,000 --> 00:03,000\nnow!"
    assert convert._parse_cue_format(text, "a.srt")[0]["text"] == f"Call {number}"


def test_short_clock_keeps_numeric_reply_before_numbered_run():
    text = ("1\n00:00,000 --> 00:01,000\n2\n00:02,000 --> 00:03,000\nA\n"
            "3\n00:04,000 --> 00:05,000\nB\n00:06,000 --> 00:07,000\nC")
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == ["2", "A", "B", "C"]


@pytest.mark.parametrize("padding", ["", "\u200f\n"])
def test_numeric_reply_does_not_confirm_a_short_clock_counter(padding):
    text = ("1\n00:00,000 --> 00:01,000\nCount\n7\n"
            f"00:02,000 --> 00:03,000\n{padding}8\n00:04,000 --> 00:05,000\n9")
    assert [r["text"] for r in convert._parse_cue_format(text, "a.srt")] == ["Count 7", "8", "9"]
