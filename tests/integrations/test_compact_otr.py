"""Exercise the queue's SRT-to-oTranscribe path with hand-edited subtitles."""
import json

import pytest

from core.integrations.otranscribe import srt_to_otr


@pytest.mark.parametrize(("first", "second", "speech"), [
    ("1\n", "2\n", "One\n\u06f2"),
    ("", "", "Year\n2026"),
    ("1\n", "", "42"),
])
def test_compact_export_keeps_timing_and_spoken_numbers(tmp_path, first, second, speech):
    path = tmp_path / "edited.srt"
    path.write_text(
        f"{first}00:00:01,500 --> 00:00:02,000\n{speech}\n"
        f"{second}00:00:03,250 --> 00:00:04,000\nA --> B",
        encoding="utf-8-sig",
    )
    html = json.loads(srt_to_otr(str(path)))["text"]
    assert html.count("<p>") == 2
    assert 'data-timestamp="1.500"' in html
    assert 'data-timestamp="3.250"' in html
    assert f"\u00a0{' '.join(speech.splitlines())}</p>" in html
    assert "\u00a0A --&gt; B</p>" in html


@pytest.mark.parametrize("width", [1, 3])
def test_compact_numbers_with_empty_middle_cue(tmp_path, width):
    path = tmp_path / "padded.srt"
    path.write_bytes(
        (f"{1:0{width}}\r\n00:01 --> 00:02\r\nHello\r\n"
         f"{2:0{width}}\r\n00:02 --> 00:03\r\n"
         f"{3:0{width}}\r\n00:03 --> 00:04\r\nGoodbye").encode("ascii")
    )
    html = json.loads(srt_to_otr(str(path)))["text"]
    assert html.count("<p>") == 2
    assert "\u00a0Hello</p>" in html
    assert "\u00a0Goodbye</p>" in html
