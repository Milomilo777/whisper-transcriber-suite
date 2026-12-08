"""A run on a volume without file IDs keeps owning its own checkpoint."""

import os

import pytest

from core import _checkpoint as cp

RUN = "0123456789abcdef"


def _write(source, **kw):
    return cp.write_checkpoint(
        str(source), backend="faster_whisper", model_name="small", language="en",
        language_probability=0.9, cfg_fingerprint="x", last_end_time=1.0,
        segments=[{"start": 0.0, "end": 1.0, "text": "one"}], checkpoint_time=1.0,
        resume_id="a" * 32, owner_run_id=RUN, protect_foreign=True, **kw,
    )


@pytest.fixture
def zero_inode_source(tmp_path, monkeypatch):
    source = tmp_path / "talk.wav"
    source.write_bytes(b"RIFF....WAVE")
    monkeypatch.setattr(cp, "checkpoint_path", lambda _p: tmp_path / "talk.checkpoint.json")
    st = os.stat(source)
    fields = list(st)
    fields[1] = 0  # st_ino
    monkeypatch.setitem(cp._RUN_IDENTITY, os.path.abspath(source), os.stat_result(fields))
    return source


def test_second_periodic_write_on_zero_inode_volume_is_still_owned(zero_inode_source):
    path = _write(zero_inode_source)
    assert b'"resume_id"' not in path.read_bytes()[:96]
    assert cp._has_checkpoint_owner(path, RUN)
    _write(zero_inode_source)  # raised "Another run created a checkpoint" before the fix


def test_zero_inode_checkpoint_is_not_owned_by_another_run(zero_inode_source):
    path = _write(zero_inode_source)
    assert not cp._has_checkpoint_owner(path, "fedcba9876543210")
