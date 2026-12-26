import json

import pytest

from core import convert
from core.subtitle_translate import Draft


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "راهنما film.srt"
    path.write_bytes(("1\r\n00:00:01,001 --> 00:00:02,001\r\n<i>Hello</i>\r\nthere!\r\n\r\n"
                      "2\r\n00:00:01,002 --> 00:00:03,456\r\nGoodbye\r\n").encode())
    return path


def test_reopen_and_preserve_versions(source, tmp_path):
    def open_it(code="fa"):
        return Draft.open(source, code, folder=tmp_path)
    draft = open_it()
    assert draft.lines[0].original == "Hello\nthere!"
    draft.keep(0, "می‌روم", 1)
    assert draft.position == 1
    assert open_it().lines[0].translation == "می‌روم"
    assert open_it().position == 1
    assert open_it("ar").empty == 2
    original = source.read_bytes()
    for changed in (original.replace(b"001", b"000"), original.replace(b"Hello", b"World")):
        source.write_bytes(changed)
        assert open_it().empty == 2
    source.write_bytes(original)
    assert open_it().empty == 1


def test_stale_writer_cannot_discard_edits(source, tmp_path):
    first, second = [Draft.open(source, "fa", folder=tmp_path) for _ in range(2)]
    first.keep(0, "درود", 1)
    with pytest.raises(ValueError):
        second.keep(0, "سلام", 1)
    assert second.lines[0].translation == ""
    assert Draft.open(source, "fa", folder=tmp_path).lines[0].translation == "درود"


def test_preserve_overlaps_empty_consent_and_collisions(source, tmp_path):
    raw = source.read_bytes()
    d = Draft.open(source, "es", folder=tmp_path)
    d.keep(0, "¡Hola!\n¿Qué tal?", 1)
    with pytest.raises(ValueError):
        d.save()
    dest = source.with_suffix(".es.srt")
    assert not dest.exists()
    dest.write_bytes(b"mine")
    out = d.save(use_original=True)
    assert out.name == dest.stem + " (1).srt"
    assert dest.read_bytes() == b"mine" and source.read_bytes() == raw
    data = convert.parse_to_segments(str(out), keep_lines=True)
    assert [(x["start"], x["end"], x["text"]) for x in data] == [
        (1.001, 2.001, "¡Hola!\n¿Qué tal?"), (1.002, 3.456, "Goodbye")]
    assert d.empty == 1


def test_vtt_and_search(tmp_path):
    source = tmp_path / "movie.VTT"
    source.write_text("WEBVTT\n\n00:01.100 --> 00:02.200\nمرحبا\n\n00:03.000 --> 00:04.000\n你好\n", encoding="utf8")
    d = Draft.open(source, "vi", folder=tmp_path)
    d.keep(0, "Chào <bạn> & tôi", 1)
    assert d.find("CHÀO") == 0 and d.find("你好") == 1
    assert d.find("absent") is None and d.find("") == 1
    d.keep(1, "Xin chào", 0)
    assert d.find("") is None
    out = d.save()
    assert out.name == "movie.vi.vtt"
    assert "Chào &lt;bạn&gt; &amp; tôi" in out.read_text("utf8")
    assert len(convert.parse_to_segments(str(out))) == 2


def test_target_limits_and_transcript(source, tmp_path):
    path = source.with_suffix(".json")
    path.write_text(json.dumps({"segments": [{"start": 0, "end": 1, "text": "Hello"}]}))
    for lang, marked in [("zh", True), ("en", False)]:
        d = Draft.open(path, lang, folder=tmp_path)
        d.keep(0, "你好世界你好世界你好", 0)
        assert d.warning(0) is marked
        assert d.save().suffix == ".srt"


@pytest.mark.parametrize("lang", ["../fa", "fa:stream", "", "fa/hi", "فارسی"])
def test_unsafe_target(source, tmp_path, lang):
    with pytest.raises(ValueError):
        Draft.open(source, lang, folder=tmp_path)


def test_refuse_ass_and_broken_source(source, tmp_path):
    source.with_suffix(".ass").write_bytes(source.read_bytes())
    with pytest.raises(ValueError):
        Draft.open(source.with_suffix(".ass"), "fr", folder=tmp_path)
    source.write_text("broken")
    with pytest.raises(ValueError):
        Draft.open(source, "fr", folder=tmp_path)


def test_partial_input_and_note_dialogue(source, tmp_path):
    source.write_bytes(source.read_bytes().replace(b"00:00:03,456", b"invalid"))
    with pytest.raises(ValueError):
        Draft.open(source, "th", folder=tmp_path)
    vtt = tmp_path / "notes.vtt"
    vtt.write_text("WEBVTT\n\nNOTE comment --> ignored\n\n00:01.000 --> 00:02.000\n"
                   "NOTE this word\n00:02.000 --> 00:03.000\nอีกครั้ง\n", encoding="utf8")
    assert Draft.open(vtt, "th", folder=tmp_path).empty == 2


def test_changed_viewer_snapshot_and_multiline_guard(source, tmp_path):
    rows = [dict(start=0, end=1, text="درود", speaker="A")]
    draft = Draft.open(source, "en", folder=tmp_path, segments=rows)
    draft.keep(0, "Hello\n\n00:00:01,120 --> 00:00:02,120\nagain", 0)
    assert len(convert.parse_to_segments(str(draft.save()))) == 1
    rows[0]["text"] = "سلام"
    assert Draft.open(source, "en", folder=tmp_path, segments=rows).empty == 1


def test_old_draft_recoverable_if_damaged(source, tmp_path):
    d = Draft.open(source, "es", folder=tmp_path)
    d.database.write_bytes(b"not a database")
    recovered = Draft.open(source, "es", folder=tmp_path)
    assert recovered.empty == 2 and recovered.damaged is not None
    assert recovered.damaged.read_bytes() == b"not a database"


def test_invisible_text(source, tmp_path):
    d = Draft.open(source, "fa", folder=tmp_path)
    d.keep(0, "\u200c\u200f", 1)
    assert d.empty == 2
    d.keep(0, "می‌خوانم", 1)
    assert d.empty == 1
