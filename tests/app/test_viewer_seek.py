"""A direct jump should land on the same sound as the decoded timeline."""
from array import array
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_sound as sound


def test_copy_waits_for_play_even_after_seek(tmp_path, monkeypatch):
    monkeypatch.setattr(sound, "SoundPlayer", Mock)
    called = threading.Event()

    def decode(*args, **kwargs):
        called.set()
        raise sound.media_audio.AudioPreparationCancelled

    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", decode)
    player = sound.Playback()
    path = tmp_path / "joined.ts"
    path.touch()
    try:
        player.open(str(path), 0, 0)
        player.child.warm.assert_called_once()
        player.seek(1000)
        assert not called.wait(.3)
        assert player.state == "Stopped"
        player.play()
        assert called.wait(2)
    finally:
        player.close()


def test_close_before_play_releases_waiter_without_decoding(tmp_path, monkeypatch):
    monkeypatch.setattr(sound, "SoundPlayer", Mock)
    decode = Mock()
    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", decode)
    path = tmp_path / "เสียง.ts"
    path.touch()
    player = sound.Playback()
    player.open(str(path), 0, 0)
    player.close()
    assert player.ready.wait(2)
    decode.assert_not_called()


@pytest.mark.parametrize("start,first,second,duration,corrupt,expected", [
    (0, -21, 0, 21, False, 21),
    (200000, -21, 0, 21, False, 0),
    (0, 200, 221, 21, False, 0),
    (0, -21, 130, 21, False, 0),
    (0, -21, 0, 80, False, 0),
    (0, -21, 0, 21, True, 0),
])
def test_reject_offsets_gaps_and_bad_packets(monkeypatch, start, first, second, duration, corrupt, expected):
    from contextlib import nullcontext
    import av

    stream = SimpleNamespace(time_base=.001, start_time=0,
                             codec_context=SimpleNamespace(frame_size=1024, sample_rate=48000))
    packets = [SimpleNamespace(pts=first, duration=21, size=1, is_corrupt=False),
               SimpleNamespace(pts=second, duration=duration, size=1, is_corrupt=corrupt)]
    container = SimpleNamespace(format=SimpleNamespace(name="mov,mp4,m4a"), start_time=start,
                                streams=SimpleNamespace(audio=[stream]), demux=lambda _: packets)
    monkeypatch.setattr(av, "open", lambda *a, **kw: nullcontext(container))
    assert sound._indexed_duration("test.m4a", 0, threading.Event()) == expected


@pytest.mark.parametrize("ext,options", [
    ("mp3", ["-q:a", "4"]), ("ogg", ["-c:a", "libvorbis"]),
    ("webm", ["-c:a", "libopus"]), ("flac", []),
])
def test_joined_packets_are_not_a_single_seekable_recording(tmp_path, ext, options):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for sound playback")
    path = tmp_path / f"عربي.{ext}"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "sine=duration=2", *options, str(path)], check=True,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert sound._indexed_duration(str(path), 0, threading.Event())
    path.write_bytes(path.read_bytes() * 2)
    assert not sound._indexed_duration(str(path), 0, threading.Event())


@pytest.mark.parametrize("ext,options", [
    ("mp3", ["-b:a", "96k"]), ("mp3", ["-q:a", "4"]),
    ("mka", ["-c:a", "libopus"]), ("webm", ["-c:a", "libopus"]),
    ("ogg", ["-c:a", "libvorbis"]), ("opus", ["-c:a", "libopus"]),
    ("flac", []), ("m4a", ["-c:a", "aac"]), ("wav", []),
    ("ts", ["-c:a", "aac", "-f", "mpegts"]),
])
def test_seek_stereo_clock_and_route(tmp_path, monkeypatch, ext, options):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for sound playback")
    source = str(tmp_path / f"گفت‌وگو 中文.{ext}")
    # Opposite polarity. A mono mix would erase the beep.
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "sine=frequency=880:sample_rate=48000:duration=4",
                    "-af", r"volume=enable=lt(t\,3):volume=0,pan=stereo|c0=c0|c1=-1*c0",
                    *options, source], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    monkeypatch.setattr(sound, "scratch_dir", lambda: tmp_path)
    path, track, length = sound.prepare(source, 0, threading.Event())
    assert (source == path) == (ext != "ts")
    assert abs(length - 4000) < 80
    capture = tmp_path / "heard.raw"
    player = sound.SoundPlayer(pcm_path=str(capture))
    try:
        player.open(path, track, 2500)
        player.play()
        deadline = time.monotonic() + 10
        while player.state not in ("Ended", "Error"):
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert player.state == "Ended", player.error
    finally:
        player.close()
        assert player.closed.wait(5)
    pcm = array("h", capture.read_bytes())
    left, right = pcm[::2], pcm[1::2]
    onset = next(i for i, sample in enumerate(left) if abs(sample) > 1000)
    error = onset / 48 - 500
    print(ext, options, "onset error ms", error)
    assert abs(error) < 80
    assert min(a * b for a, b in zip(left, right)) < -1_000_000


@pytest.mark.parametrize("factor", [1.2, .96])
def test_cumulative_drift_uses_speech_clock(tmp_path, monkeypatch, factor):
    import wave
    from core import speech_collect

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for sound playback")
    source = str(tmp_path / "گفت‌وگو.mp4")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "sine=frequency=800:duration=5:sample_rate=48000",
                    "-af", f"volume='if(between(t,4,4.1),1,0)':eval=frame,asetpts={factor}*PTS",
                    "-c:a", "aac", source], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    monkeypatch.setattr(sound, "scratch_dir", lambda: tmp_path)
    path, ordinal, _ = sound.prepare(source, 0, threading.Event())
    assert path != source and ordinal == 0
    speech = str(tmp_path / "speech.wav")
    speech_collect.write_decoded(source, speech, ordinal=0, limit=1024**2, check=lambda: None)

    def onset(filename):
        with wave.open(filename) as stream:
            samples = array("h", stream.readframes(stream.getnframes()))[::stream.getnchannels()]
            return next(i for i, sample in enumerate(samples) if abs(sample) > 300) / stream.getframerate()

    assert abs(onset(path) - onset(speech)) < .01


@pytest.mark.parametrize("toc,expected", [
    (b"\xf8", 80), (b"\xf1", 80), (b"\xf2", 80), (b"\xf3\x02", 80),
    (b"\xfb", 0), (b"\xfb\x00", 0), (b"\xfb\x07", 0), (b"\xe0", 0), (None, 0),
])
def test_opus_cadence_and_unknown_clock(monkeypatch, toc, expected):
    from contextlib import nullcontext
    import av

    class Packet:
        duration = 20
        size = 2
        is_corrupt = False

        def __init__(self, at):
            self.pts = at

        def __bytes__(self):
            return toc

    codec = SimpleNamespace(name="opus" if toc else "unknown", frame_size=0, sample_rate=48000)
    stream = SimpleNamespace(time_base=.001, start_time=0, codec_context=codec)
    # A short file must fail on the first bad packet, before drift becomes measurable.
    count = 1 if toc in (None, b"\xfb\x00", b"\xfb\x07") else 4
    container = SimpleNamespace(format=SimpleNamespace(name="matroska,webm"), start_time=0,
                                streams=SimpleNamespace(audio=[stream]),
                                demux=lambda _: [Packet(i * 20) for i in range(count)])
    monkeypatch.setattr(av, "open", lambda *a, **kw: nullcontext(container))
    assert sound._indexed_duration("音.webm", 0, threading.Event()) == expected
