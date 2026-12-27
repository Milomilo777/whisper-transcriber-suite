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
