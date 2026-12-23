"""Burning subtitles into a video whose width or height is an odd number."""
from __future__ import annotations

import shutil
import subprocess

import pytest

from core import burn_subs
from core.paths import bundled_binary


@pytest.mark.skipif(shutil.which(bundled_binary("ffmpeg")) is None
                    or shutil.which(bundled_binary("ffprobe")) is None, reason="needs ffmpeg")
def test_odd_frame_size_is_burned(tmp_path):
    video = tmp_path / "odd.mkv"
    subprocess.run([bundled_binary("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=321x241:rate=5", "-t", "1", "-c:v", "ffv1", str(video)], check=True)
    srt = tmp_path / "a.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")

    out = burn_subs.burn(str(video), str(srt), str(tmp_path / "out.mp4"))

    probed = subprocess.run([bundled_binary("ffprobe"), "-v", "error", "-show_entries",
                             "stream=width,height", "-of", "csv=p=0", out],
                            check=True, capture_output=True, text=True).stdout.split()
    assert probed == ["320,240"]
