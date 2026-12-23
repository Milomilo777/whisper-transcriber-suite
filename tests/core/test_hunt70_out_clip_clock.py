"""A clip of joined recordings is cut on the transcript's timeline, not FFmpeg's."""
from __future__ import annotations

import array
import shutil
import subprocess
import wave

import pytest

pytest.importorskip("faster_whisper")

from core import clip_export  # noqa: E402
from core.paths import bundled_binary  # noqa: E402


def _ffmpeg(*args):
    subprocess.run([bundled_binary("ffmpeg"), "-v", "error", "-y", *args], check=True)


@pytest.mark.skipif(shutil.which(bundled_binary("ffmpeg")) is None
                    or shutil.which(bundled_binary("ffprobe")) is None, reason="needs ffmpeg")
def test_clip_from_the_second_part_of_joined_recordings(tmp_path, monkeypatch):
    from core import _checkpoint

    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path / "scratch")
    for name, hertz in (("a.ts", 300), ("b.ts", 1000)):
        _ffmpeg("-f", "lavfi", "-i", f"sine=frequency={hertz}:duration=20", "-c:a", "aac",
                "-f", "mpegts", str(tmp_path / name))
    joined = tmp_path / "joined.ts"
    joined.write_bytes((tmp_path / "a.ts").read_bytes() + (tmp_path / "b.ts").read_bytes())

    # A transcript puts 25-28 s in the second recording; its clock starts again at zero.
    clip = clip_export.export_clip(str(joined), str(tmp_path / "clip.mp3"), 25.0, 28.0)

    _ffmpeg("-i", clip, "-ac", "1", "-ar", "16000", str(tmp_path / "clip.wav"))
    with wave.open(str(tmp_path / "clip.wav")) as audio:
        samples = array.array("h", audio.readframes(audio.getnframes()))[16000:32000]
    crossings = sum((left < 0) != (right < 0) for left, right in zip(samples, samples[1:]))
    assert 990 <= crossings / 2 <= 1010
    assert not list((tmp_path / "scratch").iterdir())


@pytest.mark.skipif(shutil.which(bundled_binary("ffmpeg")) is None
                    or shutil.which(bundled_binary("ffprobe")) is None, reason="needs ffmpeg")
@pytest.mark.parametrize("kind", ["ts", "mkv"])
def test_joined_videos_are_not_offered_as_video_clips(tmp_path, kind):
    part = tmp_path / f"a.{kind}"
    _ffmpeg("-f", "lavfi", "-i", "color=size=64x64:rate=10:duration=20", "-f", "lavfi", "-i",
            "sine=duration=20", "-pix_fmt", "yuv420p", "-c:a", "aac", str(part))
    joined = tmp_path / f"joined.{kind}"
    joined.write_bytes(part.read_bytes() * 2)

    assert clip_export.formats_for(str(part)) == ("mp4", "mp3")
    # FFmpeg seeks such a file by the restarted clock: the picture would be from another place.
    assert clip_export.formats_for(str(joined)) == ("mp3",)


def _stops_after(calls):
    """A cancel that comes at the given question; returns it and the number of questions."""
    asked = [0]

    def cancelled():
        asked[0] += 1
        return asked[0] >= calls
    return cancelled, asked


@pytest.mark.skipif(shutil.which(bundled_binary("ffmpeg")) is None
                    or shutil.which(bundled_binary("ffprobe")) is None, reason="needs ffmpeg")
def test_a_cancel_stops_the_reading_of_the_whole_recording(tmp_path, monkeypatch):
    from core import _checkpoint, speech_collect

    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path / "scratch")
    speech_collect.forget()
    part = tmp_path / "a.mkv"
    # A minute of picture without any sound: a cancel must not wait for the next sound.
    _ffmpeg("-f", "lavfi", "-i", "color=size=64x64:rate=10:duration=60", "-f", "lavfi", "-i",
            "sine=duration=1", "-pix_fmt", "yuv420p", "-c:a", "aac", str(part))
    cancelled, asked = _stops_after(100)
    seen: list[float] = []
    with pytest.raises(clip_export.ClipCancelled):
        clip_export.formats_for(str(part), cancel_check=cancelled, progress_cb=seen.append)
    assert asked[0] == 100
    assert clip_export.formats_for(str(part), progress_cb=seen.append) == ("mp4", "mp3")  # nothing half read is kept
    assert seen == sorted(seen[:1]) + seen[1:] and 0 < seen[-1] <= 100

    speech_collect.forget()
    _ffmpeg("-f", "lavfi", "-i", "sine=duration=60", "-c:a", "aac", "-f", "mpegts", str(tmp_path / "s.ts"))
    joined = tmp_path / "joined.ts"
    joined.write_bytes((tmp_path / "s.ts").read_bytes() * 2)
    packets = 0

    def never():
        nonlocal packets
        packets += 1
        return False

    assert speech_collect.has_own_clock(str(joined), lambda: never() and None)
    for calls in (packets // 2, packets + 50):  # while its clock is read, while its sound is decoded
        speech_collect.forget()
        cancelled, asked = _stops_after(calls)
        with pytest.raises(clip_export.ClipCancelled):
            clip_export.export_clip(str(joined), str(tmp_path / "c.mp3"), 65.0, 68.0, cancel_check=cancelled)
        assert asked[0] <= calls + 5 and speech_collect.decoding_of(str(joined)) is None
        assert not (tmp_path / "scratch").exists() or not list((tmp_path / "scratch").iterdir())
        assert not list(tmp_path.glob("c*.mp3"))
