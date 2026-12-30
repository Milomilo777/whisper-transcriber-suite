"""A Live recording the person keeps goes beside their other files and is told on the status line.
The session folder is in the cache, which anybody may empty."""
from __future__ import annotations

import os
import threading
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.domain.log_line import to_person
from app.widgets import live_tab
from core import live, recording_recovery as recovery
from core.live_dual import DualSession
from tests.timing import HANG_TIMEOUT

PCM = b"\x12\x34" * 16000


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(live._rec, "Recorder", lambda **kw: SimpleNamespace(
        start=lambda: live.write_wav(kw["output_path"], PCM, 16000),
        is_running=lambda: False, stop=lambda: None, last_error=None))
    made = live.LiveSession(lambda _: "", str(tmp_path / "live" / "20261223-101112-abcdef01"), keep_recording=True)
    made.start()
    made.stop()
    return made


def _app(folder: Path, **config):
    posted: list = []
    app = SimpleNamespace(app_config={"download_folder": str(folder), **config}, lines=[], posted=posted,
                          post_to_main=posted.append)
    app.log = app.lines.append
    return app


def _keep(app, session, **kw) -> list[str]:
    """What the status line is told."""
    live_tab._deliver_recording(app, session, live_tab._finish_recording(session, True), **kw)
    for thread in getattr(app, "_live_deliveries", []):
        thread.join(HANG_TIMEOUT)
    for callback in app.posted:
        callback()
    app.posted.clear()
    return [told[0] for line in app.lines if (told := to_person(line)) is not None and told[1] == "info"]


def test_the_kept_recording_leaves_the_cache_and_is_told(session, tmp_path):
    out = tmp_path / "Downloads"
    out.mkdir()
    app = _app(out)
    told = _keep(app, session)
    saved = out / "live-recording-20261223-101112.wav"
    assert told == [f"Saved {saved}"]
    with wave.open(str(saved), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == PCM
    assert not Path(session.work_dir).exists()


@pytest.mark.parametrize("words_first", [True, False])
def test_the_original_stays_until_the_words_are_saved(session, tmp_path, words_first):
    out = tmp_path / "out"
    out.mkdir()
    app = _app(out)
    session._text_events = session._delivered_text_events = 1
    session._journal("words")
    if words_first:
        session.transcript_saved = True
        assert len(_keep(app, session)) == 1
    else:
        assert len(_keep(app, session)) == 1
        assert Path(session.recording_path).exists()  # with its journal: found after a crash
        session.transcript_saved = True
        assert live_tab._release_one(app, session)
        for thread in app._live_deliveries:
            thread.join(HANG_TIMEOUT)
    assert not Path(session.work_dir).exists()
    assert len(list(out.iterdir())) == 1 and len(app.lines) == 1


def test_a_copy_that_fails_leaves_the_recording_where_it_is(session, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()

    def full(*_a):
        raise OSError("No space left on device")

    monkeypatch.setattr(recovery, "copy_out", full)
    app = _app(out)
    assert _keep(app, session) == []  # not "Saved": it is only in the cache
    (text, kind), = [told for line in app.lines if (told := to_person(line)) is not None]
    assert kind == "problem" and session.recording_path in text
    assert Path(session.recording_path).exists() and not list(out.iterdir())
    found, = recovery.find_recordings(tmp_path)  # offered again under Interrupted recordings
    monkeypatch.undo()
    saved = found.save_copy(out)
    with wave.open(str(saved), "rb") as wav:
        assert wav.readframes(wav.getnframes()) == PCM


def test_a_copy_cut_off_by_the_end_of_the_program_is_offered_again(session, tmp_path, monkeypatch):
    live_tab._finish_recording(session, True)
    marked = []

    def cut_off(*_a):
        marked.append((Path(session.work_dir) / recovery.MARKER).stat().st_size)
        assert recovery.find_recordings(tmp_path) == []  # not while this program copies it
        raise KeyboardInterrupt

    monkeypatch.setattr(recovery, "copy_out", cut_off)
    with pytest.raises(KeyboardInterrupt):
        session.deliver_recording(str(tmp_path / "out"))
    assert marked and marked[0] > 0
    assert len(recovery.find_recordings(tmp_path)) == 1


def test_a_meeting_of_two_sources_that_could_not_be_copied_is_found_whole(tmp_path):
    folder = tmp_path / "live" / "20261224-000000-abcdef01"
    folder.mkdir(parents=True)
    for name in (recovery.LIVE_AUDIO, recovery.COMPUTER_AUDIO):
        live.write_wav(str(folder / name), PCM, 16000)
    recovery.CaptureLease.again(folder / recovery.LIVE_AUDIO, dual=True).release()
    assert {item.source for item in recovery.find_recordings(tmp_path)} == {"mic", "loopback"}
    (folder / recovery.MARKER).unlink()
    (folder / recovery.COMPUTER_AUDIO).unlink()
    recovery.CaptureLease.again(folder / recovery.LIVE_AUDIO, dual=True).release()
    assert [item.source for item in recovery.find_recordings(tmp_path)] == ["mic"]


def test_an_existing_file_is_never_replaced(session, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    mine = out / "live-recording-20261223-101112.wav"
    mine.write_bytes(b"mine")
    assert _keep(_app(out), session) == [f"Saved {out / 'live-recording-20261223-101112 (1).wav'}"]
    assert mine.read_bytes() == b"mine"


def test_a_running_capture_is_copied_only_after_it_ended(session, tmp_path, monkeypatch):
    out = tmp_path / "out"
    alive = [True]
    monkeypatch.setattr(session, "_threads_alive", lambda: alive[0])
    monkeypatch.setattr(live.time, "sleep", lambda _s: alive.__setitem__(0, False))
    assert session.deliver_recording(str(out), wait=False) == []
    assert not out.exists()
    assert len(session.deliver_recording(str(out))) == 1


def test_at_exit_it_is_copied_before_the_app_ends(session, tmp_path):
    app = _app(tmp_path)
    live_tab._deliver_recording(app, session, live_tab._finish_recording(session, True), now=True)
    assert (tmp_path / "live-recording-20261223-101112.wav").exists()
    assert threading.current_thread() is threading.main_thread() and not app.posted and len(app.lines) == 1


@pytest.mark.parametrize("damage", [True, False])
def test_exit_reads_the_whole_copy_off_the_ui_thread(session, tmp_path, monkeypatch, damage):
    app = _app(tmp_path)
    threads = []
    opened = Path.open
    out = tmp_path / "live-recording-20261223-101112.wav"

    def observe(path, *args, **kwargs):
        if path == out and args and args[0] == "rb":
            threads.append(threading.current_thread())
            if damage and len(threads) == 1:
                stamp = path.stat()
                with opened(path, "r+b") as f:
                    f.seek(-2, os.SEEK_END)
                    f.write(b"xx")
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return opened(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    live_tab._deliver_recording(app, session, live_tab._finish_recording(session, True), now=True)
    assert threads and threading.main_thread() not in threads
    if damage:
        assert Path(session.recording_path).read_bytes()[44:] == PCM
        assert len(recovery.find_recordings(tmp_path)) == 1
        assert to_person(app.lines[0])[1] == "problem"
    else:
        assert out.read_bytes()[44:] == PCM
        assert not Path(session.recording_path).exists()


def test_exit_waits_for_a_slow_copy(session, tmp_path, monkeypatch):
    from concurrent.futures import Future

    limits = []
    wait = Future.result
    monkeypatch.setattr(Future, "result", lambda self, timeout=None: (limits.append(timeout), wait(self, timeout))[1])
    live_tab._deliver_recording(_app(tmp_path), session, live_tab._finish_recording(session, True), now=True)
    assert limits == [None] and (tmp_path / "live-recording-20261223-101112.wav").exists()


def test_audio_nobody_asked_for_stays_with_its_session(session, tmp_path):
    session._quiet.found = True  # too quiet to transcribe: kept because the text misses it
    app = _app(tmp_path / "out")
    kept = live_tab._finish_recording(session, False)
    assert kept == session.recording_path
    live_tab._deliver_recording(app, session, kept)
    assert Path(kept).exists() and [to_person(line) for line in app.lines] == [None]


def test_a_watched_or_missing_folder_is_not_used(tmp_path):
    from core.config import user_data_dir

    own = str(user_data_dir() / "live-recordings")
    out = tmp_path / "out"
    assert live_tab._output_folder(_app(out)) == own  # the drive is gone
    out.mkdir()
    assert live_tab._output_folder(_app(out)) == str(out)
    assert live_tab._output_folder(_app(out, watched_folder=str(out))) == own


def test_both_sides_of_a_two_source_session(tmp_path):
    folder = tmp_path / "live" / "20261223-101112-abcdef01"
    folder.mkdir(parents=True)
    session = DualSession(lambda _: "", str(folder))
    session.recording_path = live.write_wav(str(folder / recovery.LIVE_AUDIO), PCM, 16000)
    session.computer_path = live.write_wav(str(folder / recovery.COMPUTER_AUDIO), PCM[:8000], 48000)
    clock = folder / "live-mic.clock"
    clock.write_bytes(b"clock")
    session._tracks = [SimpleNamespace(index=SimpleNamespace(name=str(clock), close=lambda: None), device=None)]  # type: ignore[list-item]
    session.keep_recording = True
    app = _app(tmp_path)
    live_tab._deliver_recording(app, session, session.recording_path, now=True)
    out = tmp_path / "live-recording-20261223-101112"
    assert to_person(app.lines[0]) == (f"Saved {out}", "info") and len(app.lines) == 1
    assert sorted(p.name for p in out.iterdir()) == ["live-computer.wav", "live-mic.clock", "live-session.wav"]
    assert (out / "live-mic.clock").read_bytes() == b"clock"
    assert not folder.exists()


@pytest.mark.parametrize("damage", ["emptied", "cut", "deleted"])
def test_the_original_stays_when_its_copy_was_changed(session, tmp_path, damage):
    """The words are saved long after the copy was made: by then the person may have edited it."""
    out = tmp_path / "out"
    out.mkdir()
    app = _app(out)
    session._text_events = session._delivered_text_events = 1
    session._journal("words")
    _keep(app, session)
    copy = next(out.iterdir())
    if damage == "deleted":
        copy.unlink()
    else:
        copy.write_bytes(b"" if damage == "emptied" else copy.read_bytes()[:1000])
    session.transcript_saved = True
    live_tab._release_one(app, session)
    for thread in app._live_deliveries:
        thread.join(HANG_TIMEOUT)
    assert len(recovery.find_recordings(tmp_path)) == 1
    with wave.open(session.recording_path, "rb") as wav:
        assert wav.readframes(wav.getnframes()) == PCM


def test_a_refused_name_leaves_no_hidden_copy_behind(session, tmp_path, monkeypatch):
    from core import paths

    def refused(*_a, **_kw):
        raise PermissionError(13, "held")

    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(paths, "publish_new_file", refused)
    with pytest.raises(PermissionError):
        recovery.copy_out(Path(session.recording_path), out / "copy.wav")
    assert list(out.iterdir()) == [] and Path(session.recording_path).exists()


def test_identical_stamp_damaged_sound_keeps_cache(session, tmp_path):
    session._text_events = session._delivered_text_events = 1
    session._journal("你好")
    app = _app(tmp_path)
    _keep(app, session)
    copy = Path(session.delivered_files(".wav")[0])
    stamp = copy.stat()
    with copy.open("r+b") as f:
        f.seek(44)
        f.write(b"ab")
    os.utime(copy, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    live_tab._release_one(app, session)
    for thread in app._live_deliveries:
        thread.join(HANG_TIMEOUT)
    assert Path(session.recording_path).read_bytes()[44:] == PCM
    assert len(recovery.find_recordings(tmp_path)) == 1


@pytest.mark.parametrize("detail", ["ورودی‌صدا", "device removed", None])
def test_stop_reports_late_microphone_error(session, tmp_path, monkeypatch, detail):
    app = _app(tmp_path)
    app.live_session = session
    app.live_stop_btn = SimpleNamespace(configure=lambda **kw: None)
    statuses, errors = [], []
    app.live_status_var = SimpleNamespace(set=statuses.append)
    session._recorder.last_error = detail
    monkeypatch.setattr(live_tab, "_set_running", lambda *args: None)
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: errors.append(kw["detail"]))
    live_tab._stopped(app)
    assert errors == ([detail] if detail else [])
    assert (statuses[-1] == "Stopped.") == (not detail)


@pytest.mark.parametrize("fails", [False, True])
def test_release_during_verification_keeps_one_recovery_lease(session, tmp_path, monkeypatch, fails):
    app = _app(tmp_path)
    session._text_events = session._delivered_text_events = 1
    entered, resume = threading.Event(), threading.Event()
    verify = recovery.verify_copy

    def slow(*args):
        entered.set()
        assert resume.wait(HANG_TIMEOUT)
        if fails:
            raise OSError("short copy")
        verify(*args)

    monkeypatch.setattr(recovery, "verify_copy", slow)
    live_tab._deliver_recording(app, session, live_tab._finish_recording(session, True))
    try:
        assert entered.wait(HANG_TIMEOUT)
        assert live_tab._release_one(app, session)
        assert recovery.has_marker(Path(session.work_dir))
        assert recovery.find_recordings(tmp_path) == []
        live_tab._deliver_recording(app, session, session.recording_path)
        assert len(app._live_deliveries) == 1
    finally:
        resume.set()
        for thread in app._live_deliveries:
            thread.join(HANG_TIMEOUT)
    assert len(recovery.find_recordings(tmp_path)) == int(fails)
    assert Path(session.recording_path).exists() == fails
    assert recovery.has_marker(Path(session.work_dir)) == fails


def test_kept_interrupted_take_stays_in_recovery(session, tmp_path):
    session._failed_chunks = 1
    assert _keep(_app(tmp_path), session)
    assert len(recovery.find_recordings(tmp_path)) == 1
    assert Path(session.recording_path).read_bytes()[44:] == PCM


def test_keep_marks_before_delivery_worker_starts(session):
    assert live_tab._finish_recording(session, True)
    assert recovery.has_marker(Path(session.work_dir))
    session._lease.release()


def test_presaved_stop_requests_only_one_delivery(session, tmp_path, monkeypatch):
    app = _app(tmp_path)
    app.live_session = session
    app.live_stop_btn = SimpleNamespace(configure=lambda **kw: None)
    app.live_status_var = SimpleNamespace(set=lambda status: None)
    app.live_lines = ["words"]
    app._live_saved_count = session._text_events = session._delivered_text_events = 1
    requests = []
    monkeypatch.setattr(live_tab, "_set_running", lambda *args: None)
    monkeypatch.setattr(live_tab, "_deliver_recording", lambda *args: requests.append(args))
    live_tab._stopped(app, live_tab._finish_recording(session, True))
    assert len(requests) == 1
    session._lease.release()


@pytest.mark.parametrize("damaged", [True, False])
def test_dual_delivery_checks_each_writer_stamp(tmp_path, damaged):
    folder = tmp_path / "live" / "dual"
    folder.mkdir(parents=True)
    session = DualSession(lambda _: "", str(folder))
    session.recording_path = live.write_wav(str(folder / recovery.LIVE_AUDIO), PCM, 16000)
    session.computer_path = live.write_wav(str(folder / recovery.COMPUTER_AUDIO), PCM, 48000)
    for path in (session.recording_path, session.computer_path):
        device = SimpleNamespace(final_stamp=os.stat(path), is_running=lambda: False)
        session._tracks.append(SimpleNamespace(path=path, device=device, index=None))
    session._recorder = session._tracks[0].device
    if not damaged:
        assert len(session.deliver_recording(str(tmp_path))) == 2
        return
    with open(session.computer_path, "ab") as stream:
        stream.write(b"xy")
    with pytest.raises(OSError, match="Held recording changed"):
        session.deliver_recording(str(tmp_path))
    assert session.delivered_files(".wav") == [str(next(tmp_path.glob("live-recording-*/live-session.wav")))]


@pytest.mark.parametrize("phase", ["normal", "exit", "draining"])
def test_delivery_thread_refused_leaves_take_discoverable(session, tmp_path, monkeypatch, phase):
    start = threading.Thread.start
    cleanup = []
    draining = threading.Event()
    if phase == "draining":
        draining.set()
        monkeypatch.setattr(session, "_threads_alive", draining.is_set)

    def refused(thread):
        if thread.name.startswith("live-keep"):
            raise RuntimeError("cannot start thread")
        cleanup.append(thread)
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refused)
    try:
        assert _keep(_app(tmp_path), session, now=phase == "exit") == []
        if draining.is_set():
            assert cleanup and not recovery.find_recordings(tmp_path)
    finally:
        draining.clear()
        for thread in cleanup:
            thread.join(HANG_TIMEOUT)
    assert Path(session.recording_path).read_bytes()[44:] == PCM
    assert len(recovery.find_recordings(tmp_path)) == 1


def test_failed_launch_before_transcript_save_can_retry(session, tmp_path, monkeypatch):
    app = _app(tmp_path)
    session._text_events = session._delivered_text_events = 1
    session._journal("می‌شود")
    with monkeypatch.context() as patch:
        def refused(thread):
            raise RuntimeError("cannot start thread")
        patch.setattr(threading.Thread, "start", refused)
        assert _keep(app, session) == []
    assert not recovery.find_recordings(tmp_path)
    assert live_tab._release_one(app, session)
    for thread in app._live_deliveries:
        thread.join(HANG_TIMEOUT)
    assert not Path(session.work_dir).exists()
    assert next(tmp_path.glob("live-recording-*.wav")).read_bytes()[44:] == PCM


@pytest.mark.parametrize("pending", [False, True])
def test_voice_note_copy_at_clear(session, tmp_path, pending):
    session.keep_recording = False
    session.hold_for_transcription = True
    session.note_pending = pending
    session.expire_recording()
    assert Path(session.recording_path).exists() == pending
    assert len(recovery.find_recordings(tmp_path)) == int(pending)
