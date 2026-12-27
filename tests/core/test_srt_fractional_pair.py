import pytest

from core import convert


@pytest.mark.parametrize("lead", ["می‌روم", "می‌روم\n\n你好"])
def test_fractional_pair(lead):
    text = f"00:00,000 --> 00:01,000\n{lead}\n00:02.125 --> 00:03.500\n再见"
    cues = convert._parse_cue_format(text, "a.srt")
    assert [row["text"] for row in cues] == [" ".join(lead.split()), "再见"]
    assert (cues[1]["start"], cues[1]["end"]) == (2.125, 3.5)
