"""Behaviour from Subtitle Edit https://github.com/SubtitleEdit/subtitleedit
and pysubs2 https://github.com/tkarabela/pysubs2. Original fixtures.
"""
import json
import pytest
from core.convert import convert_file

@pytest.mark.parametrize("suffix,codec,clock,text,expected", [
    ("srt","utf-16-be","00:00:03,000 X1:15 X2:34 Y1:5 Y2:50","漢字","漢字"),
    ("srt","utf-32","00:00:03,0","Tiếng Việt","Tiếng Việt"),
    ("srt","utf-8-sig","00:00:03,000","١٢٣\n٤٥٦","١٢٣\n٤٥٦"),
    ("vtt","utf-8","00:03.000 align:end","甲<00:02.000><c>乙</c>","甲乙"),
    ("vtt","utf-8","00:03.000","<c.red><i>Xin</i> <b>chào</b></c>","Xin chào"),
    ("vtt","utf-8","00:03.000","A &amp; B &lt;i&gt;","A & B <i>"),
])
def test_convert_visible_payload(tmp_path,suffix,codec,clock,text,expected):
    source=tmp_path/("می‌روم [ไทย]."+suffix)
    header="WEBVTT\n\n" if suffix=="vtt" else ""
    start="00:00:01.000" if header else "00:00:01,000"
    source.write_bytes(f"{header}1\n{start} --> {clock}\n{text}\n".encode(codec))
    with open(convert_file(str(source),"json"),encoding="utf-8-sig") as f:
        rows=json.load(f)
    assert [(x["start"],x["end"],x["text"]) for x in rows]==[(1,3,expected)]

@pytest.mark.parametrize("payload,expected",[
    (r"{\k50}漢{\k50}字,かな","漢字,かな"),
    (r"{\p1}m 0 0 l 2 2{\p0}YES","YES"),
    (r"one\htwo\Nسه","one two\nسه"),
    (r"{\i1}foo{\i0},bar,baz","foo,bar,baz"),
])
def test_ass_visible_text(tmp_path,payload,expected):
    source=tmp_path/"interview.ass"
    source.write_text("[Script Info]\nScriptType: v4.00+\n[Events]\n"
                      "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                      f"Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{payload}\n",encoding="utf-16")
    with open(convert_file(str(source),"json"),encoding="utf-8-sig") as f:
        assert [row["text"] for row in json.load(f)]==[expected]
