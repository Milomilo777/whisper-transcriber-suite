"""Unsupported file sync is treated differently by tagging and long jobs."""
import errno
import os

import pytest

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


def test_voice_sync_still_propagates_write_errors(tmp_path, monkeypatch):
    path = tmp_path / "saved.wav"
    path.write_bytes(b"audio")

    def fail(fd):
        raise OSError(errno.EIO, "disk failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="disk failure"):
        tts_job._fsync_file(path)
    marker = tmp_path / "progress.json"
    with pytest.raises(OSError, match="disk failure"):
        tts_job._write_json_atomic(marker, {})
    assert not marker.exists()
