from threading import Event

import pytest

from core import chinese_script as cc


@pytest.mark.parametrize("ext", ["srt", "vtt", "txt"])
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
def test_exact_copy(tmp_path, ext, encoding):
    src = tmp_path / ("می‌نویسم" + "中"*40 + "." + ext)
    header = {"txt": "", "vtt": "WEBVTT\n\nNOTE 汉语\n\nSTYLE\n::cue { color: red }\n\n汉语\n00:01.000 --> 00:02.000 align:start\n",
              "srt": "7\r\n00:00:01,000 --> 00:00:02,000\r\n"}[ext]
    text = header + '<v 汉语>头发</v>&amp;123汉语\r\n汉语\n' + '\n'.join(
        "汉语"+suffix for suffix in ("かな", "は", "ABC", "می‌روم", "عَرَبِي١", "ไทย", "Đây", "漢字カナ"))
    src.write_bytes(text.encode(encoding))
    plan = cc.preview(src, "Hant")
    assert len(plan.changes) == 4
    assert plan.skipped == 6
    occupied = src.with_suffix(".Hant."+ext)
    occupied.write_bytes(b"mine")
    out = cc.save(plan, {plan.changes[1].index}, Event())
    assert occupied.read_bytes() == b"mine"
    expected = text.replace("头发</v>&amp;123汉语", "頭髮</v>&amp;123漢語")
    assert out.read_bytes() == expected.replace("汉语ABC", "漢語ABC").replace("汉语Đây", "漢語Đây").encode(encoding)
    assert cc.save(cc.preview(out, "Hans"), set(), Event()).read_bytes() == src.read_bytes()


@pytest.mark.parametrize("body", [b"bad", b"1\n00:00:03,000 --> 00:00:02,000\nX",
    b"1\n00:00:01,000 --> 00:00:02,000\n\xff", b"1\n00:00:01,000 --> 00:00:02,000\nX\n2\n00:00:03,000 --> 00:00:04,000\nY"])
def test_refuse(tmp_path, body):
    src = tmp_path / "x.srt"
    src.write_bytes(body)
    with pytest.raises(ValueError):
        cc.preview(src, "Hans")


def test_publication(tmp_path, monkeypatch):
    src = tmp_path / "书.txt"
    src.write_text("书", encoding="utf8")
    plan = cc.preview(src, "Hant")
    event = Event()
    event.set()
    with pytest.raises(cc.Cancelled):
        cc.save(plan, set(), event)
    event.clear()
    with pytest.raises(ValueError):
        cc.save(plan, {0}, event)
    src.write_bytes(b"new")
    with pytest.raises(ValueError):
        cc.save(plan, set(), event)
    src.write_bytes(plan.raw)
    monkeypatch.setattr(cc.convert, "_stage_output", lambda *_: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        cc.save(plan, set(), event)
    assert list(tmp_path.iterdir()) == [src]


def test_markup_and_language(tmp_path):
    src = tmp_path / "x.vtt"
    src.write_text("WEBVTT\n\n00:01.000 --> 00:02.000\n<lang ja>日本\n国</lang>\n\n"
                   "00:02.000 --> 00:03.000\n头<b>发</b>\n书{English}\n", encoding="utf8")
    plan = cc.preview(src, "Hant")
    assert [c.after for c in plan.changes] == ["頭<b>髮</b>"]
    assert plan.skipped == 3


def test_latin_speakers_and_mixed_scripts(tmp_path):
    src = tmp_path / "x.txt"
    src.write_text("SPEAKER_00: 这个OK吗\nSpeaker 1: 我们用iPhone开会\n汉语한글\n汉语ｶ\nABC", encoding="utf8")
    plan = cc.preview(src, "Hant")
    assert [c.after for c in plan.changes] == ["SPEAKER_00: 這個OK嗎", "Speaker 1: 我們用iPhone開會"]
    assert plan.skipped == 2


def test_limits(tmp_path):
    src = tmp_path / "x.txt"
    for data in [b"\n"*500000, b"x"*32769, b"\0", (b"x"*16383+b"\n")*1024+b"x"]:
        src.write_bytes(data)
        with pytest.raises(ValueError):
            cc.preview(src, "Hans")
    src.write_bytes(b"valid")
    with pytest.raises(ValueError):
        cc.preview(src, "bad")
    with pytest.raises(ValueError):
        cc.preview(src.with_suffix(".ass"), "Hans")


def test_scanner_cancel(tmp_path, monkeypatch):
    src = tmp_path / "x.txt"
    src.write_text("书", encoding="utf8")
    event = Event()
    def delay(action):
        event.set()
        action()
    monkeypatch.setattr(cc.convert, "_wait_out_scanner", delay)
    with pytest.raises(cc.Cancelled):
        cc.save(cc.preview(src, "Hant"), set(), event)
    assert list(tmp_path.iterdir()) == [src]


def test_dictionary(tmp_path, monkeypatch):
    cc._dictionary.cache_clear()
    monkeypatch.setattr(cc, "resource_base", lambda: str(tmp_path))
    (tmp_path / "core").mkdir()
    with pytest.raises(cc.Unavailable):
        cc._dictionary("Hans")
    (tmp_path / "core/opencc.zip").write_bytes(b"bad")
    with pytest.raises(cc.Unavailable):
        cc._dictionary("Hans")


def test_stage_damage(tmp_path, monkeypatch):
    src = tmp_path / "x.txt"
    src.write_text("书", encoding="utf8")
    stage = cc.convert._stage_output
    monkeypatch.setattr(cc.convert, "_stage_output", lambda p, b: stage(p, b"damaged"))
    with pytest.raises(OSError):
        cc.save(cc.preview(src, "Hant"), set(), Event())
    assert list(tmp_path.iterdir()) == [src]


@pytest.mark.parametrize("vtt", [
    "INVALID\n\n00:01.000 --> 00:02.000\n书",
    "WEBVTT\n00:01.000 --> 00:02.000\n书\n\n00:02.000 --> 00:03.000\n书",
    "WEBVTT\n\nNOTE\n00:01.000 --> 00:02.000\n书\n\n00:02.000 --> 00:03.000\n书",
    "WEBVTT\n\n00:01.000 --> 00:02.000 -->\n书",
    "WEBVTT\n\nNOTE 书",
])
def test_vtt_refuse(tmp_path, vtt):
    src = tmp_path / "x.vtt"
    src.write_text(vtt, encoding="utf8")
    with pytest.raises(ValueError):
        cc.preview(src, "Hans")


def test_preview_cancel_and_restart(tmp_path):
    src = tmp_path / "x.txt"
    src.write_text("汉语\n<b汉语\n汉语>\n頭髮", encoding="utf8")
    event = Event()
    event.set()
    with pytest.raises(cc.Cancelled):
        cc.preview(src, "Hant", event)
    event.clear()
    assert [r.index for r in cc.preview(src, "Hant", event).changes] == [0]
    assert [r.index for r in cc.preview(src, "Hans", event).changes] == [3]


def test_long_name(tmp_path):
    from pathlib import Path
    src = Path(cc.windows_io_path(str(tmp_path / ("a"*251 + ".txt"))))
    src.write_bytes("书".encode())
    out = cc.save(cc.preview(src, "Hant"), set(), Event())
    assert out.name.endswith(".Hant.txt") and out.read_bytes() == "書".encode()
