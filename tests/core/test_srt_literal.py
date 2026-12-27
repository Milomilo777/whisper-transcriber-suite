from core import convert
from core.writers import srt


def test_literal_srt_tags():
    rows = [dict(start=0, end=1, text="<music> می‌روم </music>")]
    assert "<\u2060music> می‌روم <\u2060/music>" in srt.write(rows)
    assert convert._parse_cue_format(srt.write(rows), "x.srt")[0]["text"] == rows[0]["text"]
    assert "<i>Hi</i>" in srt.write([dict(start=0, end=1, text="<i>Hi</i>")])
    assert "1 < 2" in srt.write([dict(start=0, end=1, text="1 < 2")])
