"""A complete WAV of the expected duration may still be someone else's audio."""
import threading
import wave

import pytest

from core import synthetic_audio, tts_job
from tests.core.test_tts_job import FakeEngine, _open


def _replace_audio(path):
    with wave.open(str(path), "rb") as source:
        params = source.getparams()
    replacement = b"\x34\x12" * params.nframes
    with wave.open(str(path), "wb") as target:
        target.setparams(params)
        target.writeframes(replacement)
    synthetic_audio.tag_wav(path)
    return replacement


def test_resume_does_not_splice_an_unrelated_take(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    cancel = threading.Event()
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(job, FakeEngine(1, cancel), cancel_event=cancel)
    wrong = _replace_audio(job.piece_path(0))

    result = tts_job.run(_open(tmp_path), FakeEngine())
    with wave.open(result.output_path, "rb") as joined:
        assert joined.readframes(len(wrong) // 2) != wrong


def test_finished_offer_rejects_an_unrelated_take(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)
    job = _open(tmp_path)
    tts_job.run(job, FakeEngine())
    assert _open(tmp_path).finished
    _replace_audio(job.output_path)
    assert not _open(tmp_path).finished
