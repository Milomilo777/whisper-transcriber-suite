"""A raw ADTS join has no timestamps independent of its frame sample rates."""
import subprocess

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from core import _checkpoint, media_audio, speech_collect, transcriber
from core._proc import new_session_kwargs
from tests.core.test_delayed_audio_timeline import needs_ffmpeg, _FFMPEG


@needs_ffmpeg
@pytest.mark.parametrize("first,second", [(44100, 8000), (8000, 44100), (16000, 16000)])
@pytest.mark.parametrize("cut", [False, True])
def test_adts_rate_change(tmp_path, monkeypatch, first, second, cut):
    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path)
    path = tmp_path / "صدا‌۱.aac"
    with path.open("wb") as output:
        for rate, volume in [(first, 0), (second, 1)]:
            subprocess.run([_FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            f"sine=sample_rate={rate}:duration=3", "-af", f"volume={volume}",
                            "-f", "adts", "-"], stdout=output, check=True, **new_session_kwargs())
    try:
        source = str(path)
        if cut:
            assert speech_collect.has_own_clock(source) == (first != second)
            source = transcriber._slice_audio_from(source, 3.0, tmp_path, 6.0)
        samples = speech_collect.decode_audio(source)
        assert len(samples) / 16000 == pytest.approx(3 if cut else 6, abs=0.35)
        assert np.argmax(abs(samples) > .02) / 16000 == pytest.approx(0 if cut else 3, abs=.3)
        assert all(abs(block).max() > .02 for block in np.array_split(samples[-40000:], 10))
        assert speech_collect.has_own_clock(str(path)) == (first != second)
    finally:
        media_audio.drop_decoded_copies()
