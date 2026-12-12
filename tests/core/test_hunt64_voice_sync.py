"""Unsupported file sync is treated differently by tagging and long jobs."""
import errno
import os

from core import synthetic_audio, tts_job
from tests.core.test_tts_job import FakeEngine, _open


def test_unsupported_fsync_allows_long_voice_job_like_single_wav(tmp_path, monkeypatch):
    monkeypatch.setitem(tts_job.PIECE_CHARS, "kokoro", 60)

    def unsupported(fd):
        raise OSError(errno.EINVAL, "File sync unsupported")

    monkeypatch.setattr(os, "fsync", unsupported)
    engine = FakeEngine()
    one = tmp_path / "one.wav"
    engine("One sentence.", str(one), lambda fraction: None)
    assert synthetic_audio.read_info(one)["ICMT"] == synthetic_audio.AI_COMMENT

    result = tts_job.run(_open(tmp_path), engine)
    assert synthetic_audio.read_info(result.output_path)["ICMT"] == synthetic_audio.AI_COMMENT
    assert _open(tmp_path).finished
