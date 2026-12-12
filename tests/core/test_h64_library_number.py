"""A compact SRT can omit both blank separators and cue numbers."""
import json
from pathlib import Path

from core.convert import convert_file


def test_compact_srt_keeps_the_entire_numeric_answer(tmp_path):
    source = tmp_path / "attendance.srt"
    source.write_text(
        "00:00:01,000 --> 00:00:02,000\nHow many?\n"
        "00:00:02,000 --> 00:00:03,000\n4500\n"
        "00:00:03,000 --> 00:00:04,000\npeople attended.\n",
        encoding="utf-8",
    )

    result = json.loads(Path(convert_file(str(source), "json")).read_text(encoding="utf-8"))
    assert [(cue["start"], cue["text"]) for cue in result] == [
        (1, "How many?"), (2, "4500"), (3, "people attended."),
    ]


def test_compact_srt_distinguishes_multiline_answers_and_cue_numbers():
    from core.convert import _parse_cue_format

    times = "00:00:01,000 --> 00:00:02,000\n"
    for prefix, expected in [("", "Answer 2"), ("1\n", "Answer")]:
        compact = prefix + times + "Answer\n2\n" + times + "Next\n"
        assert [s["text"] for s in _parse_cue_format(compact, "answer.srt")] == [expected, "Next"]
