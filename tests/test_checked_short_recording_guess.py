"""FFprobe's guess from the first bit rate is trusted as the exact length of a "short" recording."""
import shutil
import subprocess

import pytest

from core import media_audio

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg and ffprobe")


@pytest.mark.parametrize("name, codec", [
    ("memo.aac", ["-c:a", "aac", "-q:a", "2"]),
    ("memo.mp3", ["-c:a", "libmp3lame", "-q:a", "2", "-write_xing", "0"]),
])
def test_length_is_exact_or_unknown(tmp_path, name, codec):
    recording = tmp_path / name  # 8 s of noise, then a quiet minute: 68 s
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anoisesrc=d=8:a=0.8:seed=1,aformat=channel_layouts=stereo",
         "-f", "lavfi", "-i", "sine=f=300:d=60,volume=0.05,aformat=channel_layouts=stereo",
         "-filter_complex", "[0][1]concat=n=2:v=0:a=1", *codec, str(recording)], check=True)
    _, seconds = media_audio.track_and_duration(str(recording))
    assert seconds is None or abs(seconds - 68) < 1  # now: about 17 s and 25 s
