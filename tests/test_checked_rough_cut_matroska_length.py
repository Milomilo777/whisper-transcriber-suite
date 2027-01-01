"""MKV and WebM files whose sound ends before the picture are refused as an unsupported clock."""
import shutil
import subprocess
import threading

import pytest

from core import rough_render

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg and ffprobe")


@pytest.mark.parametrize("name, codecs", [
    ("film.mkv", ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"]),
    ("film.webm", ["-c:v", "libvpx", "-deadline", "realtime", "-c:a", "libopus"]),
])
def test_shorter_sound_in_matroska(tmp_path, name, codecs):
    film = tmp_path / name
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x120:r=25:d=6",
         "-f", "lavfi", "-i", "sine=f=440:d=5.7:r=48000", *codecs, str(film)], check=True)
    # Now: ValueError("Unsupported audio clock"). The container's length (6 s) is taken for the sound's.
    cuts = rough_render.snap(film, 0, [(2., 4.)], threading.Event())
    assert len(cuts) == 1 and abs(cuts[0][0] - 2) < .05 and abs(cuts[0][1] - 4) < .05
