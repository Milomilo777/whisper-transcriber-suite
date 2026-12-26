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
