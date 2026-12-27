"""Checkpoint durability: a write that reports success must never destroy
the previous good checkpoint, and the resume path must fall back to a
re-run instead of raising (core._checkpoint's contract). Hermetic: real
files under tmp_path, no network, no model.

Covers the defect-hunt findings D1 (transient stat failure poisons the
checkpoint, resume then deletes it), D2 (a source path with a lone
surrogate breaks every write), D3 (_flush_to_disk swallowing a failed
flush publishes an empty file), D4 (junk field types raise out of
validate_checkpoint instead of refusing) and D5 (a read-only profile
dir makes the read paths raise).
"""
from __future__ import annotations

import copy
import errno
import json
import os
import sys

import pytest

from core import _checkpoint as cp
from core._checkpoint import (
    SCHEMA_VERSION,
    load_checkpoint,
    validate_checkpoint,
    write_checkpoint,
)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path / "data")
    return tmp_path / "data"


@pytest.fixture
def source(tmp_path):
    p = tmp_path / "audio.wav"
    p.write_bytes(b"0123456789")
    return p


def _write(src, **overrides):
    kwargs = dict(
        backend="b", model_name="m", language="en", language_probability=0.9,
        cfg_fingerprint="c", last_end_time=1.0, segments=[],
        checkpoint_time=1000.0,
    )
    kwargs.update(overrides)
    return write_checkpoint(str(src), **kwargs)


def _validate(src, data):
    return validate_checkpoint(
        data, backend="b", model_name="m", cfg_fingerprint="c")


def _source_stat_blip(monkeypatch, source):
    """Make os.stat fail for the source only (other paths keep working)."""
    real_stat = os.stat
    target = os.path.abspath(str(source))

    def _blip(path, *a, **kw):
        if os.path.abspath(os.fspath(path)) == target:
            raise OSError(116, "share hiccup")
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(cp.os, "stat", _blip)
    return real_stat


def test_transient_stat_failure_keeps_the_checkpoint_resumable(
        data_dir, source, monkeypatch):
    _write(source)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    real_stat = _source_stat_blip(monkeypatch, source)
    # A momentary source-stat failure during a periodic write: the write
    # must still succeed (the segments are paid for) without poisoning it.
    _write(source)
    monkeypatch.setattr(cp.os, "stat", real_stat)

    data = load_checkpoint(str(source))
    assert data is not None
    # The resume must NOT refuse with "size has changed" (the caller
    # deletes the partial on refusal — that destroyed the captured work).
    assert _validate(source, data) == ""


def test_stat_failure_without_known_identity_stores_no_verification_fields(
        data_dir, source, monkeypatch):
    # No earlier write and no identity noted at run start: nothing to keep.
    real_stat = _source_stat_blip(monkeypatch, source)
    cp._RUN_IDENTITY.clear()
    _write(source)
    monkeypatch.setattr(cp.os, "stat", real_stat)
    data = load_checkpoint(str(source))
    assert data["source_size"] is None
    assert data["source_mtime"] is None
    # ... and such a checkpoint is refused as unverifiable, never resumed.
    assert _validate(source, data).startswith(cp.UNVERIFIABLE_PREFIX)


def test_source_path_with_a_lone_surrogate_round_trips(data_dir, tmp_path):
    # A lone UTF-16 unit exists as a file name only on Windows; on POSIX the
    # same class is an undecodable name byte (surrogateescape).
    name = "bad\ud800name.wav" if sys.platform == "win32" else os.fsdecode(b"bad\xffname.wav")
    src = tmp_path / name
    try:
        src.write_bytes(b"0123456789")
    except OSError as exc:
        if exc.errno in (errno.EILSEQ, errno.EINVAL):
            pytest.skip(f"filesystem rejects non-UTF-8 file names ({exc.strerror})")
        raise
    # Every periodic write of the whole run used to raise
    # UnicodeEncodeError here; the transcriber then disabled checkpoints.
    path = _write(src)
    assert path.exists()
    data = load_checkpoint(str(src))
    assert data is not None
    assert data["segments"] == []
    assert _validate(src, data) == ""


def test_flush_failure_propagates_instead_of_publishing(data_dir, source, monkeypatch):
    class _DeadFlush:
        def flush(self):
            raise OSError(28, "no space left on device")

        def fileno(self):
            return 1  # fsync on fd 1 may work or fail; flush raises first

    # Unsupported sync operations are tolerated, but a failed flush or genuine
    # storage error must propagate rather than publishing an unsafe generation.
    fake = _DeadFlush()
    with pytest.raises(OSError):
        cp._flush_to_disk(fake)


@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC, errno.EROFS, None])
def test_sync_failure_preserves_last_good_resume_checkpoint(data_dir, source, monkeypatch, code):
    path = _write(source, segments=[{"start": 0, "end": 1, "text": "previous completed words"}])
    previous = path.read_bytes()
    attempted = []

    def failed_sync(fd):
        attempted.append(fd)
        raise OSError(code, "synthetic checkpoint sync failure")

    monkeypatch.setattr(cp.os, "fsync", failed_sync)
    error = None
    try:
        _write(source, segments=[{"start": 0, "end": 2, "text": "next completed words"}])
    except OSError as failure:
        error = failure
    assert attempted and path.read_bytes() == previous
    assert error is not None and error.errno == code
    assert load_checkpoint(str(source))["segments"][0]["text"] == "previous completed words"
    assert not list(path.parent.glob("*.tmp"))


@pytest.mark.parametrize("code", [errno.EINVAL, errno.ENOTSUP])
def test_unsupported_sync_still_updates_the_resume_checkpoint(data_dir, source, monkeypatch, code):
    _write(source, segments=[{"start": 0, "end": 1, "text": "previous words"}])

    def unsupported(fd):
        raise OSError(code, "synthetic unsupported sync")

    monkeypatch.setattr(cp.os, "fsync", unsupported)
    _write(source, segments=[{"start": 0, "end": 2, "text": "new completed words"}])
    assert load_checkpoint(str(source))["segments"][0]["text"] == "new completed words"


def test_validate_survives_junk_field_types(data_dir, source):
    _write(source)
    data = load_checkpoint(str(source))
    for field in ("source_size", "source_mtime"):
        junk = copy.deepcopy(data)
        junk[field] = {"injected": True}
        reason = _validate(source, junk)
        assert isinstance(reason, str) and reason, field
    reason = _validate(source, {"schema_version": SCHEMA_VERSION})
    assert reason  # missing fields refuse too, never raise


def test_read_only_profile_dir_reads_are_safe(data_dir, monkeypatch):
    # A file occupying the data path (or an ACL): the READ paths
    # (has/load/sweep) must degrade to "no checkpoint", not raise into
    # the resume menu.
    blocker = data_dir.parent / "blocked"
    monkeypatch.setattr(cp, "user_data_dir", lambda: blocker)
    blocker.write_text("a file, not a directory", encoding="utf-8")
    assert cp.has_checkpoint("x.wav") is False
    assert load_checkpoint("x.wav") is None
    assert cp.sweep_partials() == 0


def test_write_still_creates_a_missing_partials_dir(data_dir, source):
    # The read paths no longer mkdir, but a WRITE into a fresh profile
    # must still create user_data_dir/partials itself.
    assert not (data_dir / "partials").exists()
    _write(source)
    assert (data_dir / "partials").is_dir()
    assert load_checkpoint(str(source)) is not None


def test_checkpoint_fields(data_dir, source):
    fields = dict(resume_id="b" * 32, owner_run_id="a" * 16, source_sample="d" * 64,
                  requested_language="fa", repair_name="x", repair_identity=(1, 2, 3), vocal_render="raw")
    data = json.loads(_write(source, **fields).read_bytes())
    assert data["source_file_stamp"] == cp._source_file_stamp(source.stat()) and data["source_full_digest"] is True
    assert dict(fields, repair_identity=[1, 2, 3]).items() <= data.items()
    old = json.loads(_write(source, source_sample="d" * 64).read_bytes())
    assert not {"requested_language", "source_sample", "source_file_stamp", "resume_id"} & old.keys()
