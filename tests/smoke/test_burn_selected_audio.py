"""Check the actual soundtrack of the Queue's MP4 with two distinct tones."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from core.paths import bundled_binary
from tests.app.test_burn_task_media import _burn


def test_burned_mp4_plays_the_selected_tone(tmp_path, monkeypatch):
    ffmpeg = shutil.which(bundled_binary("ffmpeg"))
    if not ffmpeg:
        pytest.skip("Requires ffmpeg with the subtitles filter")

    def ff(*args):
        return subprocess.check_output(
            [ffmpeg, "-nostdin", "-v", "error", *args], timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    media = tmp_path / "talk.mp4"
    ff(
        "-f", "lavfi", "-i", "color=size=320x180:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=1",
        "-map", "0:v", "-map", "1:a", "-map", "2:a",
        "-disposition:a:0", "default", "-disposition:a:1", "0", "-c:a", "aac", str(media),
    )
    srt = media.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nSecond track\n\n", encoding="utf-8")
    task = SimpleNamespace(file_path=str(media), output_paths=[str(srt)], audio_track=1)
    [out] = _burn(tmp_path, monkeypatch, task)

    def crossings(video, track):
        samples = ff("-i", str(video), "-map", f"0:a:{track}", "-ac", "1", "-ar", "8000", "-f", "u8", "-")
        return sum(a < 128 <= b for a, b in zip(samples, samples[1:]))

    default = crossings(media, 0)
    selected = crossings(media, 1)
    burned = crossings(out, 0)
    assert abs(default - 440) < 20 and abs(selected - 880) < 20
    assert abs(burned - selected) < 20, (default, selected, burned)
