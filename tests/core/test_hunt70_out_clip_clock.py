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
