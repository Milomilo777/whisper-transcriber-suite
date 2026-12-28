import io

import pytest
from app.services import download_service as ds
from tests.core.test_downloads_keep_user_files import env, _run, _task

HLS = "#EXTM3U\n" + "#EXTINF:2,\ntalk.ts\n" * 6 + "#EXT-X-ENDLIST\n"
DASH = '<MPD type="static" mediaPresentationDuration="PT12S"><Period><SegmentTemplate duration="2"/></Period></MPD>'


@pytest.mark.parametrize("manifest", [
    HLS.replace("#EXT-X-ENDLIST", ""), HLS.replace("2,", "1,", 1),
    HLS.replace("2,", "2.05,", 1), HLS.replace("#EXTINF:", "#EXT-X-DISCONTINUITY\n#EXTINF:", 1),
    HLS + "#EXT-X-CUE-OUT\n", HLS + "#EXT-X-DATERANGE:ID=ad\n", HLS + "#EXT-OATCLS-SCTE35:x\n",
    DASH.replace("static", "dynamic"), DASH.replace("<Period>", "<Period/><Period>"),
    DASH.replace('mediaPresentationDuration="PT12S"', ''), DASH.replace("SegmentTemplate", "SegmentTimeline"),
])
def test_skip_uncertain_timeline(manifest):
    assert ds._playlist_seconds(manifest) == 0


@pytest.mark.parametrize("manifest", [HLS, DASH])
def test_fixed_timeline(manifest):
    assert ds._playlist_seconds(manifest) == 12


def timed(packets):
    """Add the start time that ffprobe prints, counted from the durations of each track."""
    at, lines = {}, []
    for line in packets.splitlines():
        kind, track, duration = line.split(b",")
        lines.append(b"%s,%s,%.6f,%s\n" % (kind, track, at.get(track, 0.), duration))
        at[track] = at.get(track, 0.) + (0. if duration == b"N/A" else float(duration))
    return b"".join(lines)


@pytest.mark.parametrize("count,expected", [(0, -1), (120, 0), (109, 1)])
def test_packet_check(monkeypatch, count, expected):
    def probe(command, **kwargs):
        assert kwargs["timeout"] <= 20 and "-show_entries" in command
        kwargs["stdout"].write(timed(b"audio,0,0.100000\n" * count + (b"audio,0,1.100000\n" if count == 109 else b"")))
        return ds.subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(ds.subprocess, "run", probe)
    assert ds._packet_check("درس‌اول.mp4", 12) == expected


@pytest.mark.parametrize("packet,expected", [
    (b"audio,0,0.064\n" * 170 + b"audio,0,1.216\n" + b"video,1,0.100\n" * 112 + b"video,1,0.800\n", 1),
    (b"audio,0,0.100\n" * 50 + b"audio,0,2.100\n" + b"audio,0,0.100\n" * 49 + b"video,1,0.100\n" * 120, 1),
    (b"audio,0,0.100\n" * 100 + b"video,1,0.100\n" * 120, 0),
    (b"video,0,1.000\n" * 12, 0),
    (b"audio,1,N/A\n", 0),
    (b"subtitle,1,12.0\n", -1),
])
def test_packet_controls(monkeypatch, packet, expected):
    def probe(command, **kwargs):
        kwargs["stdout"].write(timed(packet))
        return ds.subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(ds.subprocess, "run", probe)
    assert ds._packet_check("中文.mp4", 12) == expected


@pytest.mark.parametrize("protocol,result,missing", [
    ("m3u8_native:False", -1, 0), ("http_dash_segments:False", 1, 1),
    ("m3u8_native:True", 0, 0), ("https:False", 0, 0),
])
def test_transfer_check(env, monkeypatch, protocol, result, missing):
    svc, folder, _ = env
    task = _task(folder, mode="Audio and video", output="mp4")
    monkeypatch.setenv("FAKE_YTDLP_PROTOCOL", protocol)
    calls = []
    monkeypatch.setattr(ds, "_stream_seconds", lambda url: 12)
    monkeypatch.setattr(ds, "_packet_check", lambda path, duration: calls.append(duration) or result)
    rc, reason, *_ = _run(svc, task)
    assert calls == ([] if protocol.startswith("https") else [0 if protocol.endswith("True") else 12])
    assert bool(rc) == (result < 0)
    if rc:
        assert "could not be read as audio or video" in reason
    assert task.missing_parts == missing


def test_playlist_budget(monkeypatch):
    url = "https://example.test/talk.m3u8?lang=fa"
    monkeypatch.setattr(ds.urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(HLS.encode()))
    assert ds._stream_seconds(url) == 12
    with monkeypatch.context() as patch:
        clock = iter([0, 6])
        patch.setattr(ds.time, "monotonic", lambda: next(clock))
        assert ds._stream_seconds(url) == 0
    monkeypatch.setattr(ds.offline, "require_online", lambda _: pytest.fail("unexpected network"))
    assert ds._stream_seconds("https://example.test/watch") == 0


def test_timeout_is_inconclusive(monkeypatch):
    def timeout(*args, **kwargs):
        raise ds.subprocess.TimeoutExpired("ffprobe", 15)
    monkeypatch.setattr(ds.subprocess, "run", timeout)
    assert ds._packet_check("العربية.ts", 12) == 0


@pytest.mark.parametrize("audio,expected", [(20, 2), (60, 0), (80, 0)])
def test_short_soundtrack_advisory(monkeypatch, audio, expected):
    def probe(command, **kwargs):
        kwargs["stdout"].write(timed(b"audio,0,0.1\n" * audio + b"video,1,0.1\n" * 80))
        return ds.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ds.subprocess, "run", probe)
    assert ds._packet_check("می‌روم.mp4", 8) == expected
    assert ds._packet_check("影片.mp4", 12) == 1


def test_short_soundtrack_does_not_claim_damage(env, monkeypatch):
    from tests.core.test_downloads_keep_user_files import _events

    svc, folder, _ = env
    task = _task(folder, mode="Audio and video", output="mp4")
    monkeypatch.setenv("FAKE_YTDLP_PROTOCOL", "m3u8_native:False")
    monkeypatch.setattr(ds, "_packet_check", lambda *_: 2)
    assert _run(svc, task)[0] == 0
    assert task.missing_parts == 0
    assert any("Some audio may be missing" in str(e[2]) for e in _events(svc) if e[0] == "log")


def test_short_soundtrack_without_playlist(monkeypatch):
    def probe(command, **kwargs):
        kwargs["stdout"].write(timed(b"audio,0,0.1\n" * 20 + b"video,1,0.1\n" * 80))
        return ds.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(ds.subprocess, "run", probe)
    assert ds._packet_check("影片.mp4", 0) == 0  # Live or edited.
    assert ds._packet_check("影片.mp4", None) == 2
