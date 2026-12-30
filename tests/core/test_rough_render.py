"""The timeline stays in original sample coordinates, even across many edits."""
import shutil
import subprocess
import threading
import wave


import numpy as np
import pytest

from core import rough_render as rr


needs_ffmpeg = pytest.mark.skipif(
    not all(shutil.which(rr.bundled_binary(tool)) for tool in ("ffmpeg", "ffprobe")),
    reason="Local FFmpeg tools required",
)


@needs_ffmpeg
def test_trim_clocks_and_fades(tmp_path):
    source = tmp_path / "A\u200c\u0628.wav"
    output = tmp_path / "out.wav"
    samples = np.full((32000, 2), [16000, -16000], np.int16)
    samples[8100:8200] = 0
    samples[16100:16200] = 0
    with wave.open(str(source), "wb") as sound:
        sound.setparams((2, 2, 16000, 0, "NONE", ""))
        sound.writeframes(samples.tobytes())
    cancel = threading.Event()
    a, b = rr.snap(source, 0, [(0.5, 1)], cancel)[0]
    assert 8100 < a * 16000 < 8200 and 16100 < b * 16000 < 16200
    assert rr.probe(source, 0, cancel).duration == 2
    with pytest.raises(ValueError):
        rr.probe(source, 1, cancel)
    progress = []
    rr.render(source, 0, [(0.5, 1), (0.9, 1.25)], output, cancel, progress.append)
    with wave.open(str(output)) as sound:
        assert sound.getnframes() == 20000
        data = np.frombuffer(sound.readframes(20000), "<i2").reshape(-1, 2)
        assert not data[7999:8001].any()
        assert np.array_equal(data[:7920], samples[:7920])
        assert np.array_equal(data[8080:], samples[20080:])
    assert progress == sorted(progress) and progress[-1] == 1
    with pytest.raises(FileExistsError):
        rr.render(source, 0, [(0.5, 1)], output, cancel, progress.append)
    with pytest.raises(InterruptedError):
        rr.render(source, 0, [(0.5, 1)], tmp_path / "cancel.wav", cancel, lambda _: cancel.set())


def test_bounds_and_order():
    assert rr._merge([(2, 3), (1, 2), (1.5, 2.5)], 4) == [(1, 3)]
    for cut in [(-1, 2), (2, 1), (0, 4), (0, 4.1), (0, float("nan"))]:
        with pytest.raises(ValueError):
            rr._merge([cut], 4)


@needs_ffmpeg
def test_many_cuts_on_vfr_keep_second_track_and_clocks(tmp_path):
    source, output = tmp_path / "source.mp4", tmp_path / "result.mp4"
    subprocess.run([
        rr.bundled_binary("ffmpeg"), "-v", "error", "-nostdin",
        "-f", "lavfi", "-i", "testsrc2=s=96x64:r=30:d=12",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=12",
        "-f", "lavfi", "-i", "sine=frequency=440:r=16000:d=12",
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-vf", "select='not(eq(mod(n,5),1))'",
        "-threads", "1", "-fps_mode", "vfr", str(source),
    ], check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cancel = threading.Event()
    assert rr.probe(source, 1, cancel).tracks == 2
    cuts = [(.1 * i + .03, .1 * i + .071) for i in range(100)]
    rr.render(source, 1, cuts, output, cancel, lambda x: None)
    info = rr.probe(output, 0, cancel)
    assert info.tracks == 1 and info.video
    assert info.duration == pytest.approx(7.9, abs=.002)
    assert info.video_end == pytest.approx(7.9, abs=1 / 30)
    pcm = subprocess.check_output([
        rr.bundled_binary("ffmpeg"), "-v", "error", "-nostdin", "-i", str(output),
        "-map", "0:a:0", "-f", "s16le", "pipe:1",
    ], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert np.max(np.frombuffer(pcm, "<i2")) > 1000


@needs_ffmpeg
def test_late_track(tmp_path):
    source = tmp_path / "late.mkv"
    subprocess.run([rr.bundled_binary("ffmpeg"), "-v", "error", "-nostdin",
                    "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=4", "-itsoffset", "2",
                    "-f", "lavfi", "-i", "sine=frequency=500:r=16000:d=2",
                    "-map", "0:a", "-map", "1:a", "-disposition:a:0", "0",
                    "-disposition:a:1", "default", "-c:a", "pcm_s16le", str(source)],
                   check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    cancel = threading.Event()
    info = rr.probe(source, None, cancel)
    assert info.ordinal == 1 and info.start == 0 and info.duration == 4
    out = tmp_path / "edited.wav"
    rr.render(source, 1, [(2, 3)], out, cancel, lambda x: None)
    with wave.open(str(out)) as audio:
        assert audio.getnframes() == 48000
        assert not any(audio.readframes(32000))
        assert any(audio.readframes(16000))
