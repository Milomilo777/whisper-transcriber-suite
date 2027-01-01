"""A rough cut of a film whose picture and sound do not end on the same frame cannot be saved."""
import shutil
import subprocess
import threading

import pytest

from core import rough_render

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg and ffprobe")


@pytest.mark.parametrize("picture, sound", [(6, 5.9), (5.8, 6)])
def test_film_with_uneven_ends_can_be_cut(tmp_path, picture, sound):
    film = tmp_path / "film.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=160x120:r=25:d={picture}",
         "-f", "lavfi", "-i", f"sine=f=440:d={sound}:r=48000", "-c:v", "libx264", "-preset", "ultrafast",
         "-c:a", "aac", str(film)], check=True)
    stop, saved = threading.Event(), tmp_path / "cut.mp4"
    info = rough_render.probe(film, None, stop)
    # Now: ValueError("Output duration mismatch"), raised after the whole film was encoded.
    rough_render.render(film, 0, [(2., 4.)], saved, stop, lambda share: None)
    assert abs(rough_render.probe(saved, 0, stop).duration - (info.duration - 2)) < .1
