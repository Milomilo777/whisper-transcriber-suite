"""A number inside an unspaced sentence needs its place values across cuts."""
from types import SimpleNamespace

import pytest

from core import tts_job, tts_kokoro
from tests.core.test_tts_job import FakeEngine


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


def test_existing_amount_split_keeps_progress_until_explicit_restart(tmp_path):
    text = "\u6587" * 1999 + "1234\u5186"
    voice = {"voice": "jf_alpha"}

    def reopen():
        return tts_job.open_job("kokoro", text, voice, 1.0, root=tmp_path)

    old = tts_job.Job(tmp_path, reopen().key, "kokoro", [text[:2000], text[2000:]])
    engine = FakeEngine()
    old.record(0, engine(old.pieces[0], str(old.piece_path(0)), lambda _: None))
    resumed = reopen()
    assert resumed.pieces == old.pieces and resumed.pending() == [1]
    tts_job.run(resumed, engine)
    assert engine.spoken == old.pieces
    finished = reopen()
    assert finished.finished
    finished.discard()
    assert finished.pieces == [text[:1999], text[1999:]]


def test_numeric_identifier_keeps_punctuation_lookahead():
    text = "\u6587" * 1995 + "1234.A"
    pieces = tts_job.split_text(text, 2000)
    assert "".join(map(tts_kokoro._japanese_numbers, pieces)) == text
