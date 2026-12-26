"""Only abandoned recordings may be offered, including before the first word."""
import errno
import os
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import live, recording_recovery as recovery
from core.recorder import Recorder


def take(root, name="take"):
    folder = root / "live" / name
    folder.mkdir(parents=True)
    audio = folder / "live-session.wav"
    lease = recovery.CaptureLease(audio)
    live.write_wav(str(audio), b"\x12\x34" * 24000, 16000)
    return lease, audio


@pytest.mark.parametrize("when", ["before_truncate", "after_check"])
def test_retire_only_the_original_marker(tmp_path, monkeypatch, when):
    lease, audio = take(tmp_path)
    path = lease.path
    other = b"other owner's file"
    if when == "before_truncate":
        lease._stream.seek(0)
        lease._stream.write(other)
        lease._stream.truncate()
    else:
        info = recovery._info

        def swap(entry, **kw):
            stamp = info(entry, **kw)
            if entry == path and lease._stream.closed and not stamp.st_size:
                path.rename(path.with_name("original"))
                path.write_bytes(other)
            return stamp

        monkeypatch.setattr(recovery, "_info", swap)
    lease.finish()
    assert path.read_bytes() == other


def test_another_window_never_sees_active_or_cleanly_kept_audio(tmp_path):
    lease, audio = take(tmp_path)
    journal = audio.parent / live.JOURNAL_NAME
    journal.write_text("in use\n", encoding="utf-8")
    try:
        assert recovery.find_recordings(tmp_path) == []
        assert live.find_leftover_sessions(str(audio.parent.parent)) == []
        with pytest.raises(FileExistsError):
            recovery.CaptureLease(audio)
    finally:
        journal.unlink()
        lease.finish()
    assert recovery.find_recordings(tmp_path) == []
    assert audio.exists()


def test_session_owns_files_until_the_text_is_saved(tmp_path, monkeypatch):
    folder = tmp_path / "live" / "held"
    session = live.LiveSession(lambda _: "", str(folder), keep_recording=True)
    monkeypatch.setattr(live._rec, "Recorder", lambda **kw: SimpleNamespace(
        start=lambda: live.write_wav(kw["output_path"], b"\x01\x00" * 16000, 16000),
        is_running=lambda: False, stop=lambda: None, last_error=None))
    session.start()
    session._text_events = 1
    session._journal("finished")
    session.stop()
    session.finish_recording()
    assert (folder / recovery.MARKER).exists()
    assert recovery.find_recordings(tmp_path) == []
    session.transcript_saved = True
    assert session.finish_recording() == session.recording_path
    assert not (folder / recovery.MARKER).exists()
    assert recovery.find_recordings(tmp_path) == []


def test_failed_start_cannot_clean_someone_elses_folder(tmp_path):
    lease, audio = take(tmp_path)
    lease.release()
    original = audio.read_bytes()
    other = live.LiveSession(lambda _: "", str(audio.parent))
    with pytest.raises(FileExistsError):
        other.start()
    other.finish_recording()
    assert audio.read_bytes() == original
    assert len(recovery.find_recordings(tmp_path)) == 1


def test_recorder_construction_failure_cannot_leave_a_consumer_or_lock(tmp_path, monkeypatch):
    folder = tmp_path / "live" / "failed"
    session = live.LiveSession(lambda _: "", str(folder))

    def fail(**kwargs):
        raise RuntimeError("recorder unavailable")

    monkeypatch.setattr(live._rec, "Recorder", fail)
    try:
        with pytest.raises(RuntimeError, match="recorder unavailable"):
            session.start()
        assert session.is_idle()
    finally:
        session.stop()
        session.finish_recording()
    assert not folder.exists()


def test_durable_marker_and_audio_reservation_precede_capture(tmp_path, monkeypatch):
    folder = tmp_path / "live" / "new"
    folder.mkdir(parents=True)
    audio = folder / recovery.LIVE_AUDIO
    synced = []

    def remember(path):
        assert audio.exists() and (folder / recovery.MARKER).stat().st_size
        synced.append(path)

    monkeypatch.setattr(recovery, "sync_directory", remember)
    lease = recovery.CaptureLease(audio)
    try:
        assert synced == [folder, folder.parent, tmp_path]
    finally:
        lease.finish()


@pytest.mark.skipif(os.name == "nt", reason="Directory fsync is POSIX only")
@pytest.mark.parametrize("code", [errno.EIO, errno.ENOSPC])
def test_directory_write_failure_stops_before_capture(tmp_path, monkeypatch, code):
    import stat

    def sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(code, "directory sync failed")

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(live._rec, "Recorder", lambda **_kw: pytest.fail("started capture"))
    session = live.LiveSession(lambda _: "", str(tmp_path / "live" / "take"))
    with pytest.raises(OSError, match="directory sync failed"):
        session.start()
    assert recovery.find_recordings(tmp_path) == []


def test_another_wav_cannot_replace_the_capture_before_discovery(tmp_path):
    lease, audio = take(tmp_path)
    foreign = tmp_path / "other.wav"
    live.write_wav(str(foreign), b"\x00\x01" * 16000, 16000)
    foreign.replace(audio)
    lease.release()
    if audio.stat().st_ino:
        assert recovery.find_recordings(tmp_path) == []
    assert audio.is_file()


def test_recover_before_first_word_and_ignore_legacy_kept_audio(tmp_path):
    lease, audio = take(tmp_path)
    lease.release()  # OS closes the handle on process death
    other = audio.parent.parent / "older"
    other.mkdir()
    (other / audio.name).write_bytes(audio.read_bytes())
    saved, = recovery.find_recordings(tmp_path)
    assert saved.folder == audio.parent and saved.seconds == 1.5
    assert not saved.has_text
    assert saved.started > 0
    assert recovery.find_recordings(tmp_path) == [saved]


def test_read_only_cache_can_be_recovered_but_never_bypasses_a_lock(tmp_path, monkeypatch):
    lease, audio = take(tmp_path)
    original_open = Path.open

    def read_only(path, mode="r", *args, **kwargs):
        if audio.parent in path.parents and any(c in mode for c in "wax+"):
            raise PermissionError("read-only cache")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", read_only)
    try:
        assert not recovery.find_recordings(tmp_path)
    finally:
        lease.release()
    saved, = recovery.find_recordings(tmp_path)
    assert saved.checked_folder() == audio.parent
    assert saved.save_copy(tmp_path).read_bytes() == audio.read_bytes()
    with recovery._claim(audio.parent):
        with pytest.raises(OSError):
            saved.save_copy(tmp_path)


def test_denied_marker_is_reported_and_never_read_as_a_legacy_session(tmp_path, monkeypatch):
    lease, audio = take(tmp_path)
    (audio.parent / live.JOURNAL_NAME).write_bytes(b"held\n")
    original = Path.lstat

    def denied(path):
        if path == lease.path:
            raise PermissionError("marker denied")
        return original(path)

    try:
        errors = []
        assert not recovery.find_recordings(tmp_path, on_error=errors.append)
        assert not errors
        monkeypatch.setattr(Path, "lstat", denied)
        assert not recovery.find_recordings(tmp_path, on_error=errors.append)
        assert len(errors) == 1 and "marker denied" in str(errors[0])
        assert live.find_leftover_sessions(str(audio.parent.parent)) == []
    finally:
        lease.release()


@pytest.mark.parametrize("denied", [recovery.LIVE_AUDIO, recovery.JOURNAL])
def test_unreadable_artifact_reports_the_error_and_preserves_the_other(tmp_path, monkeypatch, denied):
    lease, audio = take(tmp_path)
    lease.release()
    audio.with_name(recovery.JOURNAL).write_bytes(b"words\n")
    original = Path.lstat

    def inspect(path):
        if path == audio.with_name(denied):
            raise PermissionError("access denied")
        return original(path)

    monkeypatch.setattr(Path, "lstat", inspect)
    errors = []
    item, = recovery.find_recordings(tmp_path, on_error=errors.append)
    assert item.has_text == (denied != recovery.JOURNAL)
    assert (item.seconds is None) == (denied == recovery.LIVE_AUDIO)
    assert len(errors) == 1 and "access denied" in str(errors[0])


def test_copy_fails_closed_when_the_destination_marker_cannot_be_checked(tmp_path, monkeypatch):
    lease, _ = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)
    other, peer = take(tmp_path, "other-window")
    original = Path.lstat

    def inspect(path):
        if path == other.path:
            raise PermissionError("marker denied")
        return original(path)

    try:
        monkeypatch.setattr(Path, "lstat", inspect)
        monkeypatch.setattr(os.path, "lexists", lambda p: False)
        with pytest.raises(PermissionError, match="marker denied"):
            saved.save_copy(peer.parent)
        assert not list(peer.parent.glob("recording-*.wav"))
    finally:
        other.release()


def test_copy_syncs_the_published_name_before_it_can_be_selected(tmp_path, monkeypatch):
    lease, audio = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)

    def fail(folder):
        assert folder == tmp_path
        published, = folder.glob("recording-*.wav")
        assert published.read_bytes() == audio.read_bytes()
        raise OSError("drive disconnected")

    monkeypatch.setattr(recovery, "sync_directory", fail)
    with pytest.raises(OSError, match="drive disconnected"):
        saved.save_copy(tmp_path)
    assert recovery.find_recordings(tmp_path) == [saved]


def test_recovery_finds_a_rotated_journal_even_without_audio(tmp_path):
    lease, audio = take(tmp_path)
    lease.release()
    audio.unlink()
    journal = audio.with_name("live-journal-abcdefgh.txt")
    journal.write_bytes(b"words after Save\n")
    saved, = recovery.find_recordings(tmp_path)
    assert saved.has_text and saved.seconds is None
    assert saved.checked_folder() == journal.parent


def test_oversized_file_still_offers_the_folder_but_not_a_broken_copy(tmp_path, monkeypatch):
    lease, audio = take(tmp_path)
    lease.release()
    monkeypatch.setattr(recovery, "MAX_PCM_BYTES", 100)
    saved, = recovery.find_recordings(tmp_path)
    assert saved.seconds is None and saved.checked_folder() == audio.parent
    with pytest.raises(OSError):
        saved.save_copy(tmp_path)


@pytest.mark.parametrize("damage", ["missing", "short", "channels", "rate", "format"])
def test_journal_survives_unusable_audio(tmp_path, damage):
    lease, audio = take(tmp_path)
    lease.release()
    journal = audio.parent / live.JOURNAL_NAME
    journal.write_bytes(b"first sentence\nunfinished\xe2")
    data = bytearray(audio.read_bytes())
    if damage == "missing":
        audio.unlink()
    elif damage == "short":
        audio.write_bytes(data[:23])
    else:
        data[{"channels": 22, "rate": 25, "format": 20}[damage]] = 0
        audio.write_bytes(data)
    saved, = recovery.find_recordings(tmp_path)
    assert saved.has_text and saved.seconds is None
    assert saved.checked_folder() == audio.parent
    assert journal.read_bytes().endswith(b"\xe2")


@pytest.mark.parametrize("marker_access", ["normal", "denied"])
def test_abandoned_reference_survives_the_scratch_sweeper(tmp_path, monkeypatch, marker_access):
    from core import config, voice_clone

    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    folder = Path(voice_clone.session_work_dir())
    audio = folder / "sample_1.wav"
    lease = recovery.CaptureLease(audio)
    live.write_wav(str(audio), b"\x01\x02" * 8000, 16000)
    assert recovery.find_recordings(tmp_path) == []
    lease.release()
    with monkeypatch.context() as disk:
        if marker_access == "denied":
            original = os.lstat
            exists = os.path.lexists

            def restricted(path, *args, **kwargs):
                if os.fspath(path) == str(lease.path):
                    raise PermissionError("cannot inspect marker")
                return original(path, *args, **kwargs)

            disk.setattr(os, "lstat", restricted)
            disk.setattr(os.path, "lexists", lambda p: False if Path(p) == lease.path else exists(p))
        for _ in range(2):
            for entry in [*folder.iterdir(), folder]:
                os.utime(entry, (1, 1))
            voice_clone.sweep_old_session_dirs()
    saved, = recovery.find_recordings(tmp_path)
    assert saved.seconds == 0.5 and saved.folder == folder
    assert audio.is_file()


@pytest.mark.parametrize("failure", [False, True])
def test_reference_stop_retires_only_a_successful_recording(tmp_path, failure):
    audio = tmp_path / "voice_clone" / "take" / "sample_1.wav"
    recorder = Recorder(str(audio))
    recorder.recover_reference = True
    with recorder._open_wave(16000) as stream:
        stream.writeframes(b"\x01\x00" * 64)
    assert recovery.find_recordings(tmp_path) == []
    if failure:
        recorder.last_error = "device disconnected"
    recorder.stop()
    assert bool(recovery.find_recordings(tmp_path)) is failure
    assert audio.exists()


def test_timed_out_reference_stop_does_not_unlock_the_recorder(tmp_path):
    audio = tmp_path / "voice_clone" / "pending" / "sample_1.wav"
    recorder = Recorder(str(audio))
    recorder.recover_reference = True
    with recorder._open_wave(16000) as stream:
        stream.writeframes(b"\x01\x00" * 64)
        recorder._thread = SimpleNamespace(is_alive=lambda: True, join=lambda **kwargs: None)
        recorder.stop(timeout=0)
        assert recovery.find_recordings(tmp_path) == []
    recorder._thread = None
    recorder.stop()
    assert len(recovery.find_recordings(tmp_path)) == 1


def test_copy_repairs_both_sizes_and_an_odd_tail_without_replacing_files(tmp_path):
    lease, audio = take(tmp_path)
    lease.release()
    data = bytearray(audio.read_bytes())
    data[4:8] = b"\0" * 4
    data[40:44] = b"\xff" * 4
    data += b"\x99"
    audio.write_bytes(data)
    journal = audio.with_name(live.JOURNAL_NAME)
    journal.write_bytes(b"already finished\n")
    saved, = recovery.find_recordings(tmp_path)
    assert saved.has_text and saved.seconds == 1.5
    first = saved.save_copy(tmp_path)
    first.write_bytes(b"other work")
    second = saved.save_copy(tmp_path)
    assert first != second and first.read_bytes() == b"other work"
    with wave.open(str(second), "rb") as stream:
        assert stream.getframerate() == 16000 and stream.getnframes() == 24000
        assert stream.readframes(24000) == data[44:-1]
    assert audio.read_bytes() == data
    assert journal.read_bytes() == b"already finished\n"


def test_recovery_never_streams_to_a_visible_wav_on_drives_without_links(tmp_path, monkeypatch):
    from core import convert

    lease, audio = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)

    def no_link(*args):
        raise OSError(errno.EOPNOTSUPP, "no hard links")

    monkeypatch.setattr(os, "link", no_link)
    monkeypatch.setattr(convert, "_copy_new_output", lambda *a: pytest.fail("published a partial WAV"))
    first = saved.save_copy(tmp_path)
    second = saved.save_copy(tmp_path)
    assert first != second and first.read_bytes() == second.read_bytes() == audio.read_bytes()


def test_lock_rechecked_on_action_and_held_for_the_copy(tmp_path, monkeypatch):
    from core import convert

    lease, audio = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)
    with recovery._claim(audio.parent):
        with pytest.raises(OSError):
            saved.checked_folder()
        with pytest.raises(OSError):
            saved.save_copy(tmp_path)
    publish = convert._publish_staged_output

    def while_copying(staged, target, **kwargs):
        assert recovery.find_recordings(tmp_path) == []
        return publish(staged, target, **kwargs)

    monkeypatch.setattr(convert, "_publish_staged_output", while_copying)
    assert saved.save_copy(tmp_path).exists()
    assert recovery.find_recordings(tmp_path) == [saved]


def test_copy_failure_never_publishes_partial_audio_or_changes_source(tmp_path, monkeypatch):
    from core import _checkpoint

    lease, audio = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)
    before = audio.read_bytes()

    def fail(_stream):
        raise OSError("disk full")

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", fail)
    with pytest.raises(OSError, match="disk full"):
        saved.save_copy(tmp_path)
    assert list(tmp_path.iterdir()) == [tmp_path / "live"]
    assert audio.read_bytes() == before
    assert recovery.find_recordings(tmp_path) == [saved]


def test_replaced_or_redirected_audio_cannot_be_copied(tmp_path):
    lease, audio = take(tmp_path)
    lease.release()
    saved, = recovery.find_recordings(tmp_path)
    replacement = tmp_path / "other.wav"
    live.write_wav(str(replacement), b"\x02\x00" * 400, 16000)
    replacement.replace(audio)
    with pytest.raises(OSError):
        saved.save_copy(tmp_path)
    audio.rename(replacement)
    try:
        audio.symlink_to(replacement)
    except OSError:
        return  # Creating links can require additional privileges.
    assert recovery.find_recordings(tmp_path) == []
    with pytest.raises(OSError):
        saved.save_copy(tmp_path)
