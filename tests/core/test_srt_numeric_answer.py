from core import convert


def test_numeric_answer_before_short_clock():
    for body in ("2", "你好\n2"):
        text = f"1\n00:00:00 --> 00:00:01\n{body}\n00:02 --> 00:03\nمی‌روم"
        cues = convert._parse_cue_format(text, "a.srt")
        assert [row["text"] for row in cues] == [body.splitlines()[0], "می‌روم"]
