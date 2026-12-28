"""Rights, tags and hard links of a recording may change during a job; its content may not."""
from __future__ import annotations

import os
import shutil

import pytest

from core import media_audio, paths, transcriber as tr
from core.backends import cloud_stt
from core.server import jobs
from core.task import TranscriptionTask
from tests.core.test_preprocess_source_identity import _processor, _record

STAMP = 1_700_000_000_100_000_000


class Recording:
    """A real file whose ctime a test can move, as chmod, setfattr and ln do outside Windows."""

    def __init__(self, path, monkeypatch):
        self.path, self.moved, self.fails = path, 0, 0
        path.write_bytes(os.urandom(3_000_000))
        os.utime(path, ns=(STAMP, STAMP))
        real, real_fd = os.stat, os.fstat
        inode = real(path).st_ino

        def seen(info):
            if info.st_ino != inode:
                return info
            # The first ten values are the tuple itself, which newer Pythons do not take twice.
            values = {name: getattr(info, name) for name in ("st_atime_ns", "st_mtime_ns", "st_blocks", "st_file_attributes")
                      if hasattr(info, name)}
            return os.stat_result(tuple(info), {**values, "st_ctime_ns": info.st_ctime_ns + self.moved})

        def stat(target, *args, **kwargs):
            if target == str(path):
                if self.fails:
                    self.fails -= 1
                    raise OSError(5, "Input/output error", str(path))
            return seen(real(target, *args, **kwargs))

        monkeypatch.setattr(os, "stat", stat)
        monkeypatch.setattr(os, "fstat", lambda fd: seen(real_fd(fd)))

    def attributes(self):
        self.moved += 1_000_000

    def rewrite_in_place(self):
        """Other content under the old size and time."""
        with open(self.path, "r+b") as stream:
            stream.write(bytes(self.path.stat().st_size))
        os.utime(self.path, ns=(STAMP, STAMP))
        self.moved += 1_000_000

    def append(self):
        with open(self.path, "ab") as stream:
            stream.write(b"x")

    def replace(self):
        other = self.path.with_name("other.bin")
        other.write_bytes(os.urandom(3_000_000))
        os.utime(other, ns=(STAMP, STAMP))
        other.replace(self.path)


@pytest.fixture
def posix(monkeypatch):
    monkeypatch.setattr(paths, "_CTIME_MOVES_WITH_ATTRIBUTES", True)


@pytest.fixture
def recording(tmp_path, monkeypatch, posix):
    return Recording(tmp_path / "talk.wav", monkeypatch)


CONTENT = ["rewrite_in_place", "append", "replace"]


def test_the_decoder_guard_lets_attributes_pass(recording):
    check = paths.audio_input_guard(str(recording.path), require_stamp=True)
    for _ in range(3):
        recording.attributes()
        check()


@pytest.mark.parametrize("change", CONTENT)
def test_the_decoder_guard_stops_other_content(recording, change):
    check = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.attributes()
    check()
    getattr(recording, change)()
    with pytest.raises(paths.AudioInputChanged, match="source file changed"):
        check()


def test_windows_keeps_comparing_the_creation_time(recording, monkeypatch):
    monkeypatch.setattr(paths, "_CTIME_MOVES_WITH_ATTRIBUTES", False)
    check = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.attributes()
    with pytest.raises(paths.AudioInputChanged):
        check()


def _prepared(recording):
    task = TranscriptionTask(str(recording.path))
    tr._note_run_identity(task)
    return task, tr._source_before_processing(task)


def test_audio_preparation_lets_attributes_pass(recording):
    task, before = _prepared(recording)
    recording.attributes()
    tr._check_processed_source(task, before)


@pytest.mark.parametrize("change", CONTENT)
def test_audio_preparation_stops_other_content(recording, change):
    task, before = _prepared(recording)
    getattr(recording, change)()
    with pytest.raises(RuntimeError, match="recording changed|not complete yet"):
        tr._check_processed_source(task, before)


def test_a_resumed_run_lets_attributes_pass(recording):
    task = TranscriptionTask(str(recording.path))
    observed = os.stat(str(recording.path))
    tr._note_run_identity(task, observed=observed)
    recording.attributes()
    tr._check_processed_source(task, observed)


def test_a_cloud_engine_lets_attributes_pass_and_stops_other_content(recording):
    source = str(recording.path)
    identity = cloud_stt._source_identity(source)
    recording.attributes()
    assert cloud_stt._encode_checked(lambda *a: "piece", source, 0, 1, identity) == "piece"
    recording.rewrite_in_place()
    with pytest.raises(RuntimeError, match="recording changed"):
        cloud_stt._encode_checked(lambda *a: "piece", source, 0, 1, identity)


def test_the_server_lets_attributes_pass_and_stops_other_content(recording):
    with open(recording.path, "rb") as stream:
        before, sample = os.fstat(stream.fileno()), media_audio.stream_digest(stream)
        recording.attributes()
        assert jobs._same_recording(before, sample, stream)
    recording.rewrite_in_place()
    with open(recording.path, "rb") as stream:
        assert not jobs._same_recording(before, sample, stream)


@pytest.mark.parametrize("kind", ["denoise", "demucs"])
@pytest.mark.parametrize("change", ["attributes", "replace"])
def test_attributes_do_not_cost_the_cleaned_audio(tmp_path, monkeypatch, posix, kind, change):
    recording = Recording(tmp_path / "talk.wav", monkeypatch)
    # Same file, but audio: both processors check that the render is a whole WAV.
    _record(recording.path, b"\x10\x00", STAMP)
    process = _processor(monkeypatch, tmp_path, kind)
    copy = shutil.copyfile

    def render(src, dst, **kwargs):
        result = copy(src, dst, **kwargs)
        if str(src) == str(recording.path):
            getattr(recording, change)()
        return result

    monkeypatch.setattr(shutil, "copyfile", render)
    result = process(str(recording.path))
    assert (result != str(recording.path)) is (change == "attributes")


@pytest.fixture
def clock(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(paths.time, "sleep", waits.append)
    return waits


@pytest.mark.parametrize("check_of", ["decoder", "preparation"])
def test_a_drive_that_is_away_for_a_moment_does_not_end_the_job(recording, clock, check_of):
    task, before = _prepared(recording)
    guard = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.fails = 5
    guard() if check_of == "decoder" else tr._check_processed_source(task, before)
    assert 2.0 <= sum(clock) <= 5.0


def test_a_drive_that_stays_away_still_ends_the_job_soon(recording, clock):
    check = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.fails = 1000
    with pytest.raises(OSError, match="Input/output"):
        check()
    assert sum(clock) <= 5.0


def test_cancel_ends_the_wait_for_a_drive(recording, clock):
    check = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.fails = 1000
    token = media_audio.job_cancelled.set(lambda: len(clock) >= 2)
    try:
        with pytest.raises(OSError):
            check()
    finally:
        media_audio.job_cancelled.reset(token)
    assert len(clock) == 2


def test_the_queue_names_a_changed_recording_in_plain_words():
    from app.services.transcription_service import failure_reason

    plain = "The selected file changed. Choose it again."
    for message in (str(paths.AudioInputChanged(unverified=False)), tr._CHANGED_IN_PREPARATION,
                    "The recording changed during transcription."):
        assert failure_reason("talk.wav", message) == plain


@pytest.mark.parametrize("check_of", ["decoder", "preparation"])
def test_a_recording_that_is_still_copied_is_called_incomplete(recording, check_of):
    from app.services.transcription_service import failure_reason

    task, before = _prepared(recording)
    guard = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.append()
    with pytest.raises((OSError, RuntimeError)) as stopped:
        guard() if check_of == "decoder" else tr._check_processed_source(task, before)
    assert failure_reason("talk.wav", stopped.value) == "This file is not complete yet. Try again later."


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("check_of", ["decoder", "preparation"])
def test_longer_content_under_the_same_name_is_not_called_incomplete(recording, monkeypatch, check_of, windows):
    monkeypatch.setattr(paths, "_CTIME_MOVES_WITH_ATTRIBUTES", not windows)
    task, before = _prepared(recording)
    guard = paths.audio_input_guard(str(recording.path), require_stamp=True)
    recording.path.write_bytes(os.urandom(3_000_001))
    with pytest.raises((OSError, RuntimeError)) as stopped:
        guard() if check_of == "decoder" else tr._check_processed_source(task, before)
    assert "changed" in str(stopped.value) and "not complete" not in str(stopped.value)


@pytest.mark.skipif(os.name == "nt", reason="Windows keeps the creation time in ctime")
@pytest.mark.parametrize("change", ["rights", "link", "tag"])
def test_real_attributes_move_ctime_and_pass(tmp_path, change):
    source = tmp_path / "talk.wav"
    source.write_bytes(os.urandom(100_000))
    set_tag = getattr(os, "setxattr", None)
    if change == "tag" and set_tag is None:
        pytest.skip("This Python cannot write extended attributes here")
    before = os.stat(source).st_ctime_ns
    task = TranscriptionTask(str(source))
    tr._note_run_identity(task)
    processed = tr._source_before_processing(task)
    check = paths.audio_input_guard(str(source), require_stamp=True)
    while os.stat(source).st_ctime_ns == before:
        if change == "rights":
            source.chmod(0o700)
            source.chmod(0o600)
        elif change == "tag" and set_tag:
            set_tag(source, "user.x", os.urandom(4))
        else:
            (tmp_path / "second.wav").unlink(missing_ok=True)
            os.link(source, tmp_path / "second.wav")
    check()
    tr._check_processed_source(task, processed)
