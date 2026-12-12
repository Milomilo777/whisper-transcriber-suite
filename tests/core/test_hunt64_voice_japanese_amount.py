"""A number inside an unspaced sentence needs its place values across cuts."""
from types import SimpleNamespace

import pytest

from core import tts_job, tts_kokoro


@pytest.mark.parametrize("amount", ["1234", "1.25", "1,234", "A1234", "-1234"])
def test_long_japanese_amount_reaches_engine_with_thousands_unit(tmp_path, monkeypatch, amount):
    text = "\u6587" * 1999 + amount + "\u5186"
    voice = "jf_alpha"
    job = tts_job.open_job("kokoro", text, {"voice": voice}, 1.0, root=tmp_path)
    assert len(job.pieces) > 1 and "".join(job.pieces) == text
    requests = []

    def capture(words, **kwargs):
        requests.append(words)
        return SimpleNamespace(samples=[0.1] * 100, sample_rate=24000)

    monkeypatch.setattr(tts_kokoro, "_load", lambda lang: SimpleNamespace(generate=capture))

    def speak(piece, path, progress):
        return tts_kokoro.generate(piece, voice, path, progress_cb=progress).elapsed_seconds

    tts_job.run(job, speak)
    assert "".join(requests) == tts_kokoro._japanese_numbers(text)
