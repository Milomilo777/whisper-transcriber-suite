from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("ext,source,first", [
    ("json", '[{"text":"中文"},null,42,{"text":"ภาษาไทย"}]', "$[1]"),
    ("json", '{"segments":[{"text":"中文"},false,{},{"text":"ภาษาไทย"}]}', "$.segments[1]"),
    ("tsv", "start\tend\ttext\n0\t1\t中文\nshort\nx\t3\tbad\n4\t5\tภาษาไทย", ":3"),
    ("ass", "[Events]\nFormat: Start,End,Text\nComment: ignore\nDialogue: 0:00:00.00,0:00:01.00,中文\n"
            "Dialogue: short\nDialogue: x,y,bad\nDialogue: 0:00:04.00,0:00:05.00,ภาษาไทย", ":5"),
    ("srt", "00:00:00,000 --> 00:00:01,000\n中文\n\nx --> y\nbad\n\nx --> y\nbad\n\n"
            "00:00:04,000 --> 00:00:05,000\nภาษาไทย", ":4"),
    ("vtt", "WEBVTT\n\nNOTE ignore --> here\n\nx --> y\nbad\n\nx --> y\nbad\n\n"
            "00:00:04.000 --> 00:00:05.000\n中文 ภาษาไทย", ":5"),
    ("tsv", "start\tend\ttext\n0\t1\t中文 ภาษาไทย", None),
])
def test_partial_conversion_message(tmp_path, monkeypatch, ext, source, first):
    from app import app

    path = tmp_path / f"می‌روم.{ext}"
    path.write_text(source, encoding="utf-8")
    messages = []
    monkeypatch.setattr(app.filedialog, "askopenfilename", lambda **kw: str(path))
    monkeypatch.setattr(app.messagebox, "askyesno", lambda title, msg, **kw: messages.append(msg))
    monkeypatch.setattr(app.messagebox, "showerror", lambda title, msg, **kw: pytest.fail(msg))
    app.App.convert_transcript(SimpleNamespace(_ask_convert_format=lambda p: "txt", log=lambda msg: None))
    output = path.with_suffix(".txt").read_text("utf-8-sig")
    assert "中文" in output and "ภาษาไทย" in output
    if first:
        assert f"Skipped 2. First at {first if ext == 'json' else path.name + first}." in messages[0]
    else:
        assert "Skipped" not in messages[0]

def test_skips_are_local_and_count_adjacent_bad_clocks():
    from core import convert

    with convert.track_skipped_entries() as outer:
        convert._parse_cue_format("x --> y\nbad\nx --> y\nbad", "a.srt")
        with convert.track_skipped_entries() as inner:
            convert._parse_eaf('<ANNOTATION_DOCUMENT><REF_ANNOTATION ANNOTATION_ID="r"/>'
                               '<ALIGNABLE_ANNOTATION/></ANNOTATION_DOCUMENT>', "a.eaf")
        convert._parse_tsv("bad", "test.tsv")
    convert._parse_tsv("bad", "after.tsv")
    assert (outer.count, outer.first) == (3, "a.srt:1")
    assert (inner.count, inner.first) == (2, "r")
