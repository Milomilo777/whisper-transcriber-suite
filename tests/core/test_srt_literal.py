from core import convert
from core.writers import srt


def test_literal_srt_tags():
    rows = [dict(start=0, end=1, text="<music> می‌روم </music>")]
    assert "<\u2060music> می‌روم <\u2060/music>" in srt.write(rows)
    assert convert._parse_cue_format(srt.write(rows), "x.srt")[0]["text"] == rows[0]["text"]
    assert "<i>Hi</i>" in srt.write([dict(start=0, end=1, text="<i>Hi</i>")])
    assert "1 < 2" in srt.write([dict(start=0, end=1, text="1 < 2")])


def test_bilingual_labels():
    from core.writers import bilingual_srt

    rows = [dict(start=0, end=1, text="<music> می‌روم")]
    output = bilingual_srt.write(rows, ["<song> 中文 <i>Hi</i>"])
    assert "<\u2060music> می‌روم\n<\u2060song> 中文 <i>Hi</i>" in output
    assert convert._parse_cue_format(output, "a.srt")[0]["text"] == "<music> می‌روم <song> 中文 Hi"
