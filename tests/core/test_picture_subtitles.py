"""Whole-track bitmap extraction, with no installed OCR or media required."""
from threading import Event

import pytest

from core import picture_subtitles as pic
from core.media_audio import repair_identity


def test_tracks():
    streams = [dict(index=i, codec_type="subtitle", codec_name=c, disposition={"forced": i == 0},
                    tags={"language": "fas"}) for i, c in enumerate(
                        ["hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "ass"])]
    assert [t.forced for t in pic.tracks(streams)] == [True, False, False]
    assert pic.language("sv") == "swe"
    assert pic.language("per") == "fas"
    assert pic.language("ger") == "deu"
    assert pic.language("chi") == "chi_sim"
    assert pic.language("../../bad") == "eng"


def test_positions_and_flags():
    pgs = pic.Composition()
    pgs.feed(bytes.fromhex("16 001b 07800438 10000080000002 0000004000e1005f 0001010000e10398"))
    assert pgs.size == (1920, 1080)
    assert pgs.forced == [True, False]
    with pytest.raises(ValueError):
        pic.Composition().feed(bytes.fromhex("17 0005 00"))
    with pytest.raises(ValueError):
        pgs.feed(bytes.fromhex("16 0004 00"))


def cue(text="می‌روم", x=300, y=30):
    return dict(start=2.01, end=4.08, text=text, width=800, height=500, w=200, h=40,
                x=x, y=y, png=b"image", forced=True, doubtful=False)


@pytest.fixture
def result(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    video = tmp_path / "電影 می‌روم.mkv"
    video.write_bytes(b"original")
    return pic.Result(video, repair_identity(video), [cue(), cue("你好", y=440)], [])


def test_publication(result):
    original = result.source.with_suffix(".srt")
    original.write_bytes(b"existing")
    saved = pic.publish(result, result.rows)
    assert original.read_bytes() == b"existing"
    assert len(saved) == 2
    assert saved[0].read_text("utf8").count("00:00:02,010 --> 00:00:04,080") == 2
    ass = saved[1].read_text("utf8")
    assert "می‌روم" in ass and "你好" in ass and r"\pos(400,50)" in ass
    assert pic.publish(result, result.rows) == saved
    saved[0].write_bytes(b"changed")
    assert pic.publish(result, result.rows)[0] != saved[0]
    assert saved[0].read_bytes() == b"changed"


def test_stale(result):
    result.source.write_bytes(b"different")
    with pytest.raises(ValueError):
        pic.publish(result, result.rows)
    assert not list(result.source.parent.glob("*.srt"))


def test_bottom(result):
    result.rows = [cue(y=430)]
    assert len(pic.publish(result, result.rows)) == 1


def test_cancel():
    stop = Event()
    stop.set()
    with pytest.raises(InterruptedError):
        pic.command(["unused"], stop)


def tsv(page, text, score=96):
    return (f"1\t{page}\t0\t0\t0\t0\t0\t0\t300\t40\t-1\t\n"
            f"5\t{page}\t1\t1\t1\t1\t8\t8\t80\t20\t{score}\t{text}\n")


@pytest.mark.parametrize("lang,raw,expected", [
    ("eng", "| saw him", "I saw him"), ("eng", "A | b", "A | b"), ("eng", "| 21", "| 21"),
    ("fas", "| می‌روم", "| می‌روم"), ("ara", "أهلاً ٣", "أهلاً ٣"), ("vie", "đẹp", "đẹp"),
    ("tha", "สวัสดี", "สวัสดี"), ("chi_sim", "大家好", "大家好"),
])
def test_words(lang, raw, expected):
    assert pic.words(tsv(1, raw), lang) == (expected, False)
    assert pic.words(tsv(1, raw, 30), lang) == (expected, True)
    assert pic.words("", lang) == ("?", True)


def test_dvd_forced():
    assert pic.dvd_forced(bytes.fromhex("000b00040000000400ff"))
    assert not pic.dvd_forced(bytes.fromhex("000b00040000000401ff"))


def test_batch(tmp_path, monkeypatch):
    calls = []
    rows = [dict(png=png, vertical=False, multi=False, doubtful=False) for png in [b"a", b"b", b"a"]]

    def fake(args, stop, data, cwd=None):
        calls.append(data)
        if cwd:
            assert (cwd / "1.png").read_bytes() == b"b"
            return tsv(1, "") + tsv(2, "two")
        assert args[6] == "13"
        return tsv(1, "one")

    monkeypatch.setattr(pic, "command", fake)
    for _ in range(2):
        pic.recognize(tmp_path, "", ["eng"], "eng", rows, Event())
        assert [(r["text"], r["doubtful"]) for r in rows] == [("one", True), ("two", False), ("one", True)]
    assert calls == [b"0.png\n1.png\n", b"a"]
    for bad in [tsv(1, "only"), tsv(2, "two") + tsv(1, "one")]:
        monkeypatch.setattr(pic, "command", lambda *args: bad)
        with pytest.raises(ValueError):
            pic.recognize(tmp_path, "", ["fas"], "fas", rows, Event())


def test_resume_pair(result, monkeypatch):
    stage = pic.stage

    def interrupted(target, data):
        if target.suffix == ".ass":
            raise OSError("disk full")
        stage(target, data)

    monkeypatch.setattr(pic, "stage", interrupted)
    with pytest.raises(OSError):
        pic.publish(result, result.rows)
    assert result.source.with_suffix(".srt").exists()
    monkeypatch.setattr(pic, "stage", stage)
    assert pic.publish(result, result.rows) == [result.source.with_suffix(ext) for ext in (".srt", ".ass")]


@pytest.mark.parametrize("change", [dict(x=-1), dict(y=500), dict(text=" "), dict(start=3), dict(png=b"other")])
def test_invalid_edits(result, change):
    with pytest.raises(ValueError):
        pic.publish(result, [dict(result.rows[0], **change), result.rows[1]])
    assert not list(result.source.parent.glob("*.srt"))


def test_whole_track(result, monkeypatch):
    streams = [dict(index=1, codec_name="hdmv_pgs_subtitle", codec_type="subtitle")]
    track, = pic.tracks(streams)
    monkeypatch.setattr(pic, "probe", lambda *_: dict(streams=streams))
    monkeypatch.setattr(pic, "installed", lambda *_: ("ocr", ["eng"]))
    monkeypatch.setattr(pic, "command", lambda *a: tsv(1, "sign"))
    monkeypatch.setattr(pic, "_frames", lambda *_: iter([
        (1, 0, 7, (800, 600), True, [(b"a", 8, 12, 31, 10, False)]),
        (1, 0, 7, (800, 600), False, [(b"a", 9, 12, 31, 10, False)]),
        (3, 0, 7, (800, 600), False, None),
        (5, 6, 7, (800, 600), False, [(b"a", 9, 12, 31, 10, False)]),
    ]))
    args = result.source, result.identity, track, Event(), lambda *a: None
    with pytest.raises(pic.MissingOCR):
        pic.extract(*args, lang="fas")
    with pytest.raises(ValueError):
        pic.extract(result.source, result.identity, track._replace(index=2), Event(), lambda *a: None)
    out = pic.extract(*args)
    assert [(r["start"], r["end"], r["doubtful"]) for r in out.rows] == [(1, 3, True), (1, 3, True), (5, 6, False)]
    assert [r["x"] for r in pic.extract(*args, forced_only=True).rows] == [8]


def test_incomplete(result):
    with pytest.raises(ValueError):
        pic.publish(result, result.rows[:1])

@pytest.mark.parametrize("corrupt", ["[", r'["\ud800",false]'])
def test_cache_corrupt(tmp_path, monkeypatch, corrupt):
    monkeypatch.setattr(pic, "command", lambda *args: tsv(1, "again"))
    rows = [dict(png=b"a", vertical=False, multi=False, doubtful=False)]
    pic.recognize(tmp_path, "", [], "eng", rows, Event())
    path, = tmp_path.glob("*.json")
    path.write_text(corrupt)
    rows[0]["text"] = ""
    pic.recognize(tmp_path, "", [], "eng", rows, Event())
    assert rows[0]["text"] == "again"


def test_black_letters():
    from io import BytesIO
    from types import SimpleNamespace

    from PIL import Image
    rect = SimpleNamespace(width=30, height=20, x=0, y=0,
                           planes=[(bytes(10) + bytes([1])*10 + bytes(10))*20])
    state = pic.Composition()
    state.feed(bytes.fromhex("14 000c 0000 0010808000 01108080ff"))
    (png, *_), = pic.pictures(rect, state.palettes[0])
    assert Image.open(BytesIO(png)).getextrema() == (0, 255)


def test_cancel_publication(result, monkeypatch):
    stop = Event()
    stage = pic.stage

    def cancel(target, data):
        stage(target, data)
        stop.set()

    monkeypatch.setattr(pic, "stage", cancel)
    with pytest.raises(InterruptedError):
        pic.publish(result, result.rows, stop)
    assert not result.source.with_suffix(".srt").exists()


def test_preexisting_identical(result):
    path = result.source.with_suffix(".srt")
    path.write_text(pic.srt.write(result.rows), encoding="utf8", newline="")
    assert pic.publish(result, result.rows)[0] != path


def test_stalled_ocr(monkeypatch):
    import subprocess

    stop = Event()

    class Process:
        returncode = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def communicate(self, data, timeout):
            stop.set()
            raise subprocess.TimeoutExpired("ocr", timeout)

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -1

    proc = Process()
    monkeypatch.setattr(pic.subprocess, "Popen", lambda *a, **kw: proc)
    with pytest.raises(InterruptedError):
        pic.command(["ocr"], stop)
    assert proc.returncode == -1


@pytest.mark.parametrize("start,end,duration,expected", [
    (-.04, .5, 10, (0, .5)), (3.02, 0, 3, (3.02, 5.02)),
    (3, 0, 600, (3, 5)), (3, 2, 10, (3, 5)),
])
def test_doubtful_clock(result, monkeypatch, start, end, duration, expected):
    streams = [dict(index=1, codec_name="hdmv_pgs_subtitle", codec_type="subtitle")]
    track, = pic.tracks(streams)
    monkeypatch.setattr(pic, "probe", lambda *_: dict(streams=streams))
    monkeypatch.setattr(pic, "installed", lambda *_: ("ocr", ["fas"]))
    monkeypatch.setattr(pic, "command", lambda *a: tsv(1, "می‌روم"))
    frames = sorted([(1, 2), (start, end)])
    monkeypatch.setattr(pic, "_frames", lambda *_: (
        (a, b, duration, (800, 600), False, [(b"a", 8, 12, 31, 10, False)]) for a, b in frames))
    out = pic.extract(result.source, result.identity, track, Event(), lambda *a: None, lang="fas")
    assert sorted((r["start"], r["end"], r["doubtful"]) for r in out.rows) == sorted([
        (1, 2, False), (*expected, True)])
    assert out.paths[0].read_text("utf8").count("می‌روم") == 2
