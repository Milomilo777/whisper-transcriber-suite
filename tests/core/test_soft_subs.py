from threading import Event

import pytest

from core import soft_subs as soft


def test_overlap(tmp_path):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nA\n\n2\n00:00:01,000 --> 00:00:03,000\nB\n")
    with pytest.raises(ValueError):
        soft.cues(srt)


@pytest.mark.parametrize("kind,codec", [("video", "vp9"), ("subtitle", "mov_text"),
                                        ("audio", "opus"), ("data", "bin_data"), ("video", "h264")])
def test_extra_stream(kind, codec):
    video = {"codec_type": "video", "codec_name": "h264"}
    assert soft.layout([video]) == (0, [])
    with pytest.raises(ValueError):
        soft.layout([video, {"codec_type": kind, "codec_name": codec}])


def test_no_replace(tmp_path):
    src = tmp_path / "a.mp4"
    src.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        soft.save(src, tmp_path / "sub.srt", src, b"sub")
    assert src.read_bytes() == b"old"


@pytest.mark.parametrize("failure", ["change", "cancel", "disk", "race", "wrong"])
def test_stage(tmp_path, monkeypatch, failure):
    video, srt, dest = [tmp_path / p for p in ("a.mp4", "a.srt", "b.mp4")]
    video.write_bytes(b"original")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf8")
    stop = Event()
    video_info = dict(codec_type="video", codec_name="h264")
    track = dict(codec_type="subtitle", codec_name="mov_text", index=1)
    monkeypatch.setattr(soft.sub, "probe", lambda path, *_: dict(
        streams=[video_info] if path == video else [video_info, track], format=dict(duration=2)))
    rows = soft.cues(srt)
    monkeypatch.setattr(soft.sub, "read_track", lambda *_: [] if failure == "wrong" else rows)

    def run(tool, args, *_):
        from pathlib import Path
        Path(args[-1]).write_bytes(b"copy")
        if failure == "change":
            srt.write_bytes(b"changed")
        if failure == "cancel":
            stop.set()
        if failure == "disk":
            raise OSError("full")
        if failure == "race":
            dest.write_bytes(b"winner")

    monkeypatch.setattr(soft.sub, "run", run)
    if failure == "race":
        from pathlib import Path
        final = soft.save(video, srt, dest, srt.read_bytes(), cancel=stop)
        assert Path(final).read_bytes() == b"copy"
        assert dest.read_bytes() == b"winner"
    else:
        with pytest.raises((OSError, ValueError)):
            soft.save(video, srt, dest, srt.read_bytes(), cancel=stop)
        assert set(tmp_path.iterdir()) == {video, srt}
    assert video.read_bytes() == b"original"


@pytest.mark.parametrize("tail", ["bad --> bad\nB", "00:00:02,000 --> 00:00:03,000\n"])
def test_partial_cues(tmp_path, tail):
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nA\n\n2\n" + tail)
    with pytest.raises(ValueError):
        soft.cues(srt)


def test_literal_arrow(tmp_path):
    srt = tmp_path / "arrow.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nA --> B\n")
    assert soft.cues(srt)[0]["text"] == "A --> B"
