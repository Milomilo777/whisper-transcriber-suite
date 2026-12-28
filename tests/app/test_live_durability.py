"""Live captions never lose words: journal, deferred cleanup, Stop debounce.

Drives the real ``live_tab`` stop/save/exit functions and a real
``core.live.LiveSession`` with a fake recorder and a fake transcriber. No
audio device, no model and no Tk root is created.
"""
from __future__ import annotations

import array
import math
import os
import threading
import time
import types
import wave
from pathlib import Path

import pytest

from app.widgets import live_tab
from core import live
from core.recorder import Recorder
from tests.timing import HANG_TIMEOUT

RATE = 16_000


def _pcm(seconds: float, amplitude: float) -> bytes:
    n = int(seconds * RATE)
    peak = int(amplitude * 32767)
    return array.array(
        "h", (int(peak * math.sin(2 * math.pi * 220.0 * i / RATE)) for i in range(n))
    ).tobytes()


def _blocks(data: bytes, block_s: float = 0.064):
    step = int(block_s * RATE) * 2
    for i in range(0, len(data), step):
        yield data[i:i + step]


class FakeRecorder:
    """Stands in for core.recorder.Recorder; writes a placeholder session WAV."""

    def __init__(self, output_path, mode="mic", device_index=None,
                 sample_rate=RATE, on_frames=None):
        self.output_path = output_path
        self.last_error = None
        self._running = False

    def start(self):
        os.makedirs(os.path.dirname(self.output_path), exist_ok=True)
        with open(self.output_path, "wb") as fh:
            fh.write(b"RIFFfake-session-recording" * 100)
        self._running = True

    def stop(self, *, timeout=5.0):
        self._running = False
        return self.output_path

    def is_running(self):
        return self._running


class FakeTranscriber:
    def __init__(self, delay=0.0, text="sentence", gate=None):
        self.delay = delay
        self.gate = gate  # when set, a chunk is not transcribed until it is set
        self.text = text
        self.stopped = threading.Event()
        self.calls = 0

    def transcribe_chunk(self, wav_path):
        self.calls += 1
        n = self.calls
        if self.gate is not None and not self.gate.wait(timeout=HANG_TIMEOUT):
            raise RuntimeError("gate never opened")
        if self.stopped.wait(timeout=self.delay):
            raise RuntimeError("Live session stopped.")
        return {"text": f"{self.text}-{n}", "language": "en"}

    def stop(self):
        self.stopped.set()

    def is_running(self):
        return not self.stopped.is_set()


class _Var:
    def __init__(self, value=""):
        self.v = value

    def set(self, v):
        self.v = v

    def get(self):
        return self.v


class _Widget:
    def __init__(self):
        self.opts = {}

    def configure(self, **kw):
        self.opts.update(kw)

    config = configure


class _Text:
    def yview(self):
        return (0.0, 1.0)

    def index(self, i):
        return "1.0"

    def insert(self, where, text):
        pass

    def see(self, where):
        pass


def _make_app(session, transcriber, tmp_path):
    app = types.SimpleNamespace()
    app.live_session = session
    app.live_transcriber = transcriber
    app.live_lines = []
    app._live_saved_count = 0
    app._live_held = []
    app._live_stop_reason = ""
    app.app_config = {"download_folder": str(tmp_path / "dl")}
    os.makedirs(app.app_config["download_folder"], exist_ok=True)
    for name in ("live_stop_btn", "live_start_btn", "live_source_combo", "live_lang_combo",
                 "live_device_combo", "live_model_btn", "live_model_dl_btn"):
        setattr(app, name, _Widget())
    app.live_text = _Text()
    app.live_status_var = _Var()
    app.live_source_var = _Var("Microphone")
    app.live_lang_var = _Var("English")
    app.live_keep_var = _Var(False)
    app.logged = []
    app.log = app.logged.append
    app.posted = []
    app.post_to_main = app.posted.append
    return app


@pytest.fixture(autouse=True)
def _no_real_device(monkeypatch):
    monkeypatch.setattr(live._rec, "Recorder", FakeRecorder)
    monkeypatch.setattr(live_tab.script_fonts, "tag_script_lines", lambda *a, **k: None)


def _spoken_session(tmp_path, *, delay=0.0, sentences=1, gate=None):
    t = FakeTranscriber(delay=delay, gate=gate)
    s = live.LiveSession(transcribe_chunk=t.transcribe_chunk,
                         work_dir=str(tmp_path / "live" / "run1"))
    s.start()
    for _ in range(sentences):
        for b in _blocks(_pcm(2.0, 0.5)):
            s._on_frames(b, RATE)
        for b in _blocks(_pcm(0.6, 0.0)):
            s._on_frames(b, RATE)
    return s, t


def _wait(cond, timeout=HANG_TIMEOUT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _run_stop(app):
    """Press Stop once and run the posted callbacks like the Tk thread."""
    live_tab._stop(app)
    assert _wait(lambda: any("_stopped" in f.__code__.co_names for f in app.posted))
    for fn in list(app.posted):
        fn()
    app.posted.clear()


def test_loopback_without_packets_transcribes_before_stop(tmp_path, monkeypatch):
    import sys

    pcm = _pcm(1.0, 0.5)
    blocks = iter(_blocks(pcm))
    current = b""

    def available():
        nonlocal current
        current = next(blocks, b"")
        return len(current) // 2

    stream = types.SimpleNamespace(get_read_available=available,
                                   read=lambda *a, **k: current,
                                   stop_stream=lambda: None, close=lambda: None)

    class Driver:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get_default_wasapi_loopback(self):
            return {"index": 0, "defaultSampleRate": RATE, "maxInputChannels": 1}

        def open(self, **kwargs):
            return stream

    monkeypatch.setitem(sys.modules, "pyaudiowpatch", types.SimpleNamespace(PyAudio=Driver, paInt16=8))
    monkeypatch.setattr(live._rec, "Recorder", Recorder)
    monkeypatch.setattr(live._rec, "loopback_available", lambda: True)
    t = FakeTranscriber()
    session = live.LiveSession(transcribe_chunk=t.transcribe_chunk, mode="loopback",
                               work_dir=str(tmp_path))
    session.start()
    try:
        assert _wait(lambda: session.unsaved_text, timeout=HANG_TIMEOUT)
    finally:
        session.stop()
    assert t.calls == 1
    with wave.open(session.recording_path, "rb") as recording:
        assert recording.readframes(recording.getnframes()) == pcm


@pytest.mark.parametrize("finish", ["stop", "exit", "save_new", "stop_exit"])
def test_clear_while_listening_keeps_unsaved_session_artifacts(tmp_path, finish):
    from unittest.mock import Mock

    session, transcriber = _spoken_session(tmp_path)
    app = _make_app(session, transcriber, tmp_path)
    if finish == "stop_exit":
        app.live_accurate_btn = Mock()
    try:
        def text_visible():
            live_tab._poll_once(app)
            return app.live_lines == ["sentence-1"]

        assert _wait(text_visible)
        live_tab._clear(app)
        if finish == "exit":
            live_tab.stop_live_session(app)
        else:
            if finish == "save_new":
                for pcm in _blocks(_pcm(2.0, 0.5) + _pcm(0.6, 0.0)):
                    session._on_frames(pcm, RATE)
            _run_stop(app)
            if finish == "stop_exit":
                assert app._live_take is session
                live_tab.stop_live_session(app)
        expected = "sentence-1\n"
        if finish == "save_new":
            saved = live_tab.autosave_unsaved_transcript(app)
            assert Path(saved).read_text(encoding="utf-8") == "sentence-2\n"
            expected += "sentence-2\n"
        assert Path(session.journal_path).read_text(encoding="utf-8") == expected
        assert Path(session.recording_path).is_file()
    finally:
        session.stop()


def test_live_clear_recovery_notice_uses_the_ui_language(tmp_path):
    from app import i18n
    from tests.app.i18n_walk import is_pseudo_marked

    logs = []
    app = types.SimpleNamespace(log=logs.append)
    session = types.SimpleNamespace(unsaved_text=True, cleared_unsaved_text=True, work_dir=tmp_path)
    language = i18n.current_language()
    try:
        i18n.set_language(i18n.PSEUDO_LOCALE)
        live_tab._hold_session(app, session)
    finally:
        i18n.set_language(language)
    assert len(logs) == 1
    assert is_pseudo_marked(logs[0])
    assert f"\n{tmp_path}" in logs[0]


def test_save_before_clear_does_not_mark_new_text_saved(tmp_path, monkeypatch):
    app = _make_app(None, None, tmp_path)
    app.live_lines.append("before clear")
    target = tmp_path / "saved.txt"

    def choose_path(**kwargs):
        live_tab._clear(app)
        app.live_lines.append("after clear")
        return str(target)

    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", choose_path)
    assert live_tab._save(app)
    assert target.read_text(encoding="utf-8") == "before clear\n"
    assert live_tab.has_unsaved_transcript(app)


@pytest.mark.parametrize("stage", ["loading", "opening_capture", "capture_ready", "load_failed"])
def test_exit_tears_down_unpublished_live_start(tmp_path, monkeypatch, stage):
    from app.services import live_service

    loading = threading.Event()
    ready = threading.Event()
    stopped = threading.Event()
    failure_cleanup = threading.Event()
    allow_cleanup = threading.Event()
    opening_capture = threading.Event()
    allow_capture = threading.Event()
    capture_closed = threading.Event()
    exited = threading.Event()

    class StartingTranscriber:
        def __init__(self, *args, **kwargs):
            pass

        def start(self, *, wait_ready=True):
            loading.set()
            if wait_ready:
                self.wait_ready()

        def wait_ready(self):
            assert ready.wait(HANG_TIMEOUT)
            if stage == "load_failed":
                raise RuntimeError("model load failed")

        def stop(self):
            if stage == "load_failed":
                failure_cleanup.set()
                assert allow_cleanup.wait(HANG_TIMEOUT)
            stopped.set()
            ready.set()

        def transcribe_chunk(self, path):
            raise AssertionError("no audio was fed")

    pending = tmp_path / "pending"
    app = _make_app(None, None, tmp_path)
    app.entry_file = "gui.py"
    start_capture = live.LiveSession.start
    stop_capture = live.LiveSession.stop

    def open_capture(session):
        opening_capture.set()
        assert allow_capture.wait(HANG_TIMEOUT)
        start_capture(session)

    def close_capture(session, **kwargs):
        stop_capture(session, **kwargs)
        capture_closed.set()

    def exit_app():
        live_tab.stop_live_session(app)
        exited.set()

    if stage == "opening_capture":
        monkeypatch.setattr(live.LiveSession, "start", open_capture)
        monkeypatch.setattr(live.LiveSession, "stop", close_capture)
    monkeypatch.setattr(live_service, "LiveTranscriber", StartingTranscriber)
    monkeypatch.setattr(live, "session_work_dir", lambda: str(pending))
    monkeypatch.setattr(live_tab, "_prepare_live_model", lambda *a: None)
    monkeypatch.setattr(live_tab, "_report_leftover_sessions", lambda *a: None)
    monkeypatch.setattr(live_tab, "_selected_device_index", lambda *a: None)
    monkeypatch.setattr(live_tab, "_schedule_poll", lambda *a: pytest.fail("started while closing"))
    live_tab._start_session(app, "mic")
    close_thread = threading.Thread(target=exit_app, daemon=True)
    try:
        assert loading.wait(HANG_TIMEOUT)
        if stage != "loading":
            ready.set()
        if stage == "capture_ready":
            assert _wait(lambda: app.posted, timeout=HANG_TIMEOUT)
        elif stage == "opening_capture":
            assert opening_capture.wait(HANG_TIMEOUT)
        elif stage == "load_failed":
            assert failure_cleanup.wait(HANG_TIMEOUT)
        app._closing = True
        startup = app._live_startup
        close_thread.start()
        if stage == "load_failed":
            assert startup.cancel.wait(HANG_TIMEOUT), "exit never reached the startup"
            assert not exited.wait(0.25), "exit abandoned the worker during teardown"
            allow_cleanup.set()
        assert exited.wait(HANG_TIMEOUT), "exit waited for the native capture startup"
        assert stopped.is_set()
        if stage == "opening_capture":
            allow_capture.set()
            assert capture_closed.wait(HANG_TIMEOUT)
            assert _wait(lambda: not (pending / "live-session.wav").exists())
        for callback in app.posted:
            callback()
        assert app.live_session is None
        assert not (pending / "live-session.wav").exists()
    finally:
        ready.set()
        allow_cleanup.set()
        allow_capture.set()
        if close_thread.ident is not None:
            close_thread.join(HANG_TIMEOUT)


def test_prepare_live_model_refreshes_picker_after_download(tmp_path, monkeypatch):
    from core import hardware, live_model, model_manager

    app = _make_app(None, None, tmp_path)
    refreshed = []
    monkeypatch.setattr(hardware, "detect_device_for", lambda cfg: ("cpu", "int8"))
    monkeypatch.setattr(live_model, "resolve_live_slug", lambda *a: "tiny")
    monkeypatch.setattr(live_model, "live_model_config", lambda *a: {})
    monkeypatch.setattr(live_model, "is_downloaded", lambda *a: False)
    monkeypatch.setattr(model_manager, "ensure_model", lambda *a, **k: None)
    monkeypatch.setattr(live_tab, "_rebuild_model_menu", lambda *a: refreshed.append("menu"))
    monkeypatch.setattr(live_tab, "_refresh_model_status", lambda *a: refreshed.append("status"))
    assert live_tab._prepare_live_model(app, "en") == "tiny"
    assert not refreshed
    for callback in app.posted:
        callback()
    assert refreshed == ["menu", "status"]


# ------------------------------------------------------------ the journal


def test_text_reaches_the_journal_before_it_is_shown(tmp_path):
    gate = threading.Event()  # no chunk is transcribed before the spy is installed
    s, t = _spoken_session(tmp_path, gate=gate)
    seen: list[str] = []
    real_emit = s._emit

    def spy(event):
        if event.kind == "text":
            with open(s.journal_path, encoding="utf-8") as fh:
                seen.append(fh.read())
        real_emit(event)

    s._emit = spy  # type: ignore[method-assign]
    gate.set()
    s.stop_capture()
    assert s.wait_drained(timeout=HANG_TIMEOUT)
    assert seen and "sentence-1" in seen[0], "journal must hold the text when the event is sent"


def test_journal_is_one_utf8_line_per_sentence(tmp_path):
    s = live.LiveSession(transcribe_chunk=lambda p: "", work_dir=str(tmp_path / "w"))
    os.makedirs(s.work_dir)
    s._journal("Hello\nworld")
    s._journal("سلام دنیا")
    with open(s.journal_path, encoding="utf-8", newline="") as fh:
        assert fh.read() == "Hello world\nسلام دنیا\n"


def test_journal_failure_does_not_stop_the_session(tmp_path):
    s = live.LiveSession(transcribe_chunk=lambda p: "", work_dir=str(tmp_path / "missing" / "w"))
    s._journal("no folder, no crash")  # OSError is logged, not raised


# ------------------------------------------- audio stays until text is safe


def test_stop_keeps_audio_and_journal_until_the_text_is_saved(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    assert app.live_lines, "the sentence reached the window"
    assert os.path.isfile(s.recording_path), "session audio must survive Stop"
    assert os.path.isfile(s.journal_path), "journal must survive Stop"
    assert len(app._live_held) == 1


def test_autosave_then_releases_audio_and_journal(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    folder = s.work_dir
    assert live_tab.autosave_unsaved_transcript(app)
    assert app._live_held == []
    assert not os.path.exists(folder), "saved text: the folder may go"


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("fault", ["file", "directory"])
def test_failed_transcript_sync_cannot_release_recovery_files(tmp_path, monkeypatch, manual, fault):
    from core import _checkpoint, recording_recovery

    session, transcriber = _spoken_session(tmp_path)
    app = _make_app(session, transcriber, tmp_path)
    _run_stop(app)
    target = tmp_path / "out.txt"
    errors = []
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: errors.append(kw))
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))

    def fail(_item):
        raise OSError("delayed write failure")

    with monkeypatch.context() as faults:
        if fault == "file":
            faults.setattr(_checkpoint, "_strict_sync", fail)
        else:
            faults.setattr(recording_recovery, "sync_directory", fail)
        if manual:
            assert not live_tab._save(app)
            assert errors
        else:
            assert not live_tab.autosave_unsaved_transcript(app)
    assert app._live_held and live_tab.has_unsaved_transcript(app)
    assert Path(session.recording_path).exists()
    assert "sentence-1" in Path(session.journal_path).read_text(encoding="utf-8")
    assert (Path(session.work_dir) / recording_recovery.MARKER).exists()
    if manual and fault == "directory":
        assert "sentence-1" in target.read_text(encoding="utf-8")
    assert live_tab._save(app)
    assert not app._live_held


def test_save_dialog_releases_the_session_files(tmp_path, monkeypatch):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    target = tmp_path / "out.txt"
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    assert live_tab._save(app)
    assert "sentence-1" in target.read_text(encoding="utf-8")
    assert not os.path.exists(s.work_dir)


def test_clear_does_not_delete_unsaved_session_files(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    live_tab._clear(app)
    assert os.path.isfile(s.journal_path) and os.path.isfile(s.recording_path)


@pytest.mark.parametrize("clear_before_stop", [False, True])
def test_cleared_journal_unlocks_only_after_stop(tmp_path, clear_before_stop):
    from core import recording_recovery

    session, transcriber = _spoken_session(tmp_path)
    app = _make_app(session, transcriber, tmp_path)
    if clear_before_stop:
        def received():
            live_tab._poll_once(app)
            return bool(app.live_lines)

        assert _wait(received)
        live_tab._clear(app)
        assert not recording_recovery.find_recordings(tmp_path)
    _run_stop(app)
    if not clear_before_stop:
        assert not recording_recovery.find_recordings(tmp_path)
        live_tab._clear(app)
    # Keep a strong reference. Discovery must not depend on GC.
    recovered, = recording_recovery.find_recordings(tmp_path)
    assert recovered.has_text and recovered.folder == Path(session.work_dir)
    assert Path(session.recording_path).is_file()


def test_stop_with_no_speech_still_cleans_up(tmp_path):
    t = FakeTranscriber()
    s = live.LiveSession(transcribe_chunk=t.transcribe_chunk,
                         work_dir=str(tmp_path / "live" / "empty"))
    s.start()
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    assert not os.path.exists(s.work_dir)
    assert app._live_held == []


def test_exit_without_a_saved_transcript_keeps_files_but_saves_text(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    s.stop_capture()
    s.wait_drained(timeout=HANG_TIMEOUT)
    live_tab.stop_live_session(app)
    saved = list((tmp_path / "dl").glob("live-transcript-*.txt"))
    assert saved and "sentence-1" in saved[0].read_text(encoding="utf-8")
    assert not os.path.exists(s.work_dir), "text autosaved: the files may go"


def test_exit_keeps_the_files_when_the_autosave_fails(tmp_path, monkeypatch):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    s.stop_capture()
    s.wait_drained(timeout=HANG_TIMEOUT)
    monkeypatch.setattr(live_tab, "autosave_unsaved_transcript", lambda a: "")
    live_tab.stop_live_session(app)
    assert os.path.isfile(s.journal_path) and os.path.isfile(s.recording_path)


def test_exit_discard_choice_releases_the_files(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    app._live_exit_discard = True
    s.stop_capture()
    s.wait_drained(timeout=HANG_TIMEOUT)
    live_tab.stop_live_session(app)
    assert not os.path.exists(s.work_dir)


@pytest.mark.parametrize("when", ["dialog", "drain", "unchanged", "full", "busy"])
def test_exit_no_only_discards_the_visible_revision(tmp_path, monkeypatch, when):
    from tkinter import messagebox

    session, worker = _spoken_session(tmp_path)
    app = _make_app(session, worker, tmp_path)
    session.stop_capture()
    session.wait_drained(timeout=HANG_TIMEOUT)
    live_tab._poll_once(app)
    assert app.live_lines == ["sentence-1"]

    def late():
        session._publish_text({}, "می‌روم 中文", "fa", 3., 16000)

    def decline(*args, **kwargs):
        if when == "dialog":
            late()
            live_tab._poll_once(app)
        return False

    monkeypatch.setattr(messagebox, "askyesnocancel", decline)
    assert live_tab.save_before_exit(app)
    if when in ("drain", "full"):
        late()
    if when == "full":
        def full(*args, **kwargs):
            raise OSError("disk full")
        monkeypatch.setattr(live_tab, "_save_text_atomically", full)
    if when == "busy":
        monkeypatch.setattr(session, "is_idle", lambda: False)
    live_tab.stop_live_session(app)
    files = list((tmp_path / "dl").glob("live-transcript-*.txt"))
    if when in ("drain", "dialog"):
        saved, = files
        assert saved.read_text(encoding="utf8") == "می‌روم 中文\n"
    else:
        assert not files
    if when == "unchanged":
        assert not Path(session.recording_path).exists()
    if when in ("full", "busy"):
        assert Path(session.recording_path).is_file()
        assert not session.transcript_saved


# --------------------------------------------------------- leftover scan


def test_leftover_sessions_are_listed_and_never_deleted(tmp_path):
    root = tmp_path / "live"
    has_text = root / "a-has-text"
    empty = root / "b-empty-journal"
    nojournal = root / "c-old-wav-only"
    mine = root / "d-mine"
    for d in (has_text, empty, nojournal, mine):
        d.mkdir(parents=True)
        (d / "live-session.wav").write_bytes(b"RIFF")
    (has_text / live.JOURNAL_NAME).write_text("words\n", encoding="utf-8")
    (empty / live.JOURNAL_NAME).write_text("  \n", encoding="utf-8")
    (mine / live.JOURNAL_NAME).write_text("held\n", encoding="utf-8")
    found = live.find_leftover_sessions(str(root), exclude=(str(mine),))
    assert found == [str(has_text)]
    assert all((d / "live-session.wav").exists() for d in (has_text, empty, nojournal, mine))
    assert live.find_leftover_sessions(str(tmp_path / "nope")) == []


def test_start_logs_leftover_folders(tmp_path, monkeypatch):
    left = tmp_path / "live" / "old"
    left.mkdir(parents=True)
    (left / live.JOURNAL_NAME).write_text("lost words\n", encoding="utf-8")
    import core.config as cfg

    monkeypatch.setattr(cfg, "user_cache_dir", lambda: tmp_path)
    app = _make_app(None, None, tmp_path)
    live_tab._report_leftover_sessions(app)
    assert any(str(left) in line for line in app.logged)
    assert (left / live.JOURNAL_NAME).exists()


# ------------------------------------------------------- Stop double-click


def test_double_click_on_stop_does_not_discard_the_last_sentence(tmp_path):
    s, t = _spoken_session(tmp_path, delay=0.8)
    app = _make_app(s, t, tmp_path)
    live_tab._stop(app)
    assert app._live_draining
    live_tab._stop(app)  # the second click of a double-click, a few ms later
    assert not s._discard.is_set(), "the second press must be ignored"
    assert app.live_stop_btn.opts.get("state") != "disabled"
    assert _wait(lambda: any("_stopped" in f.__code__.co_names for f in app.posted))
    for fn in list(app.posted):
        fn()
    assert app.live_lines == ["sentence-1"], "the last sentence must survive"


def test_a_later_second_press_still_discards(tmp_path):
    s, t = _spoken_session(tmp_path, delay=5.0)
    app = _make_app(s, t, tmp_path)
    live_tab._stop(app)
    app._live_stop_at -= live_tab._STOP_DEBOUNCE_S + 1.0  # the user waited
    live_tab._stop(app)
    assert _wait(s._discard.is_set)
    assert _wait(lambda: any("_stopped" in f.__code__.co_names for f in app.posted))
    for fn in list(app.posted):
        fn()
    assert any("Discard rest" in line and "discarded" in line for line in app.logged)


# ----------------------------------------- audio kept when words are missing


def _plain_session(tmp_path):
    s = live.LiveSession(transcribe_chunk=lambda p: "", work_dir=str(tmp_path / "w"))
    os.makedirs(s.work_dir)
    s.recording_path = os.path.join(s.work_dir, "live-session.wav")
    with open(s.recording_path, "wb") as fh:
        fh.write(b"RIFF")
    return s


def test_complete_session_audio_is_still_deleted(tmp_path):
    s = _plain_session(tmp_path)
    assert s.incomplete_reason == ""
    assert s.finish_recording() == ""
    assert not os.path.exists(s.work_dir)


@pytest.mark.parametrize("attr, value, word", [
    ("dropped_chunks", 2, "skipped"),
    ("_failed_chunks", 1, "failed"),
    ("_discarded_chunks", 3, "discarded"),
    ("_queued", 1, "not transcribed"),
])
def test_audio_is_kept_when_words_are_missing(tmp_path, attr, value, word):
    s = _plain_session(tmp_path)
    setattr(s, attr, value)
    assert word in s.incomplete_reason
    assert s.finish_recording() == s.recording_path
    assert os.path.isfile(s.recording_path)


def test_a_failed_chunk_marks_the_session_incomplete(tmp_path):
    def boom(path):
        raise RuntimeError("worker died")

    s = live.LiveSession(transcribe_chunk=boom, work_dir=str(tmp_path / "live" / "f"),
                         max_consecutive_errors=99)
    s.start()
    for b in _blocks(_pcm(2.0, 0.5)):
        s._on_frames(b, RATE)
    for b in _blocks(_pcm(0.6, 0.0)):
        s._on_frames(b, RATE)
    s.stop_capture()
    assert s.wait_drained(timeout=HANG_TIMEOUT)
    assert "failed" in s.incomplete_reason
    assert s.finish_recording() == s.recording_path
    from core import recording_recovery

    item, = recording_recovery.find_recordings(tmp_path)
    assert item.folder == Path(s.work_dir)


def test_worker_death_before_first_caption_leaves_audio_in_recovery(tmp_path):
    from core import recording_recovery

    worker = FakeTranscriber()
    session = live.LiveSession(worker.transcribe_chunk, str(tmp_path / "live" / "worker"))
    session.start()
    # Real PCM on disk, still too little for even one caption.
    live.write_wav(session.recording_path, b"\x01\x02" * 1024, RATE)
    app = _make_app(session, worker, tmp_path)
    app.after = lambda _delay, callback: None
    worker.stop()
    live_tab._check_health(app)
    assert _wait(lambda: bool(app.posted))
    for callback in app.posted:
        callback()
    assert app.live_session is None
    item, = recording_recovery.find_recordings(tmp_path)
    assert item.seconds == 1024 / RATE and not item.has_text


def test_discard_rest_keeps_the_session_audio(tmp_path):
    s, t = _spoken_session(tmp_path, delay=5.0)
    app = _make_app(s, t, tmp_path)
    live_tab._stop(app)
    app._live_stop_at -= live_tab._STOP_DEBOUNCE_S + 1.0
    live_tab._stop(app)
    assert _wait(lambda: any("_stopped" in f.__code__.co_names for f in app.posted))
    for fn in list(app.posted):
        fn()
    assert os.path.isfile(s.recording_path), "discarded words: the audio is the only copy"
    assert any("discarded" in line and "kept at" in line for line in app.logged)


def test_exit_in_the_middle_of_a_sentence_saves_its_words(tmp_path):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    for b in _blocks(_pcm(1.2, 0.5)):  # still speaking, no pause yet
        s._on_frames(b, RATE)
    live_tab.stop_live_session(app)
    saved = list((tmp_path / "dl").glob("live-transcript-*.txt"))
    assert saved and "sentence-2" in saved[0].read_text(encoding="utf-8")


def test_exit_after_quiet_speech_keeps_its_recording(tmp_path):
    s, t = _spoken_session(tmp_path, sentences=0)
    app = _make_app(s, t, tmp_path)
    s._quiet.found = True
    live_tab.stop_live_session(app)
    assert t.calls == 0 and os.path.isfile(s.recording_path)


def test_stop_after_quiet_speech_says_where_the_recording_is(tmp_path):
    s, t = _spoken_session(tmp_path, sentences=0)
    app = _make_app(s, t, tmp_path)
    s._quiet.found = True
    _run_stop(app)
    assert os.path.isfile(s.recording_path)
    assert any(s.recording_path in line and "too quiet" in line for line in app.logged)


def test_exit_with_a_backlog_never_deletes_the_audio(tmp_path):
    gate = threading.Event()
    s, t = _spoken_session(tmp_path, sentences=2, gate=gate)
    app = _make_app(s, t, tmp_path)
    try:
        assert _wait(lambda: t.calls > 0)
        live_tab.stop_live_session(app)  # The gate keeps a chunk in flight past the stop timeout.
        assert os.path.isfile(s.recording_path)
    finally:
        t.stop()
        gate.set()
    assert _wait(lambda: not s._threads_alive())
    assert _wait(lambda: not any(th.name == "live-cleanup" for th in threading.enumerate()))
    assert os.path.isfile(s.recording_path), "lost chunks: the audio must outlive the cleanup too"


def test_exit_with_a_late_event_does_not_release_the_session(tmp_path):
    gate = threading.Event()
    s, t = _spoken_session(tmp_path, gate=gate)
    app = _make_app(s, types.SimpleNamespace(stop=lambda: None), tmp_path)  # the model finishes anyway
    app.live_lines = ["earlier line"]  # something to autosave
    live_tab.stop_live_session(app)  # the chunk is still in the model: not settled
    assert s.transcript_saved is False
    gate.set()  # the final sentence arrives AFTER the autosave
    assert _wait(lambda: not s._threads_alive())
    assert _wait(lambda: not any(th.name == "live-cleanup" for th in threading.enumerate()))
    with open(s.journal_path, encoding="utf-8") as fh:
        assert "sentence-1" in fh.read(), "the late sentence must stay in the journal"
    assert os.path.isfile(s.recording_path)
    saved = list((tmp_path / "dl").glob("live-transcript-*.txt"))
    assert saved and "sentence-1" not in saved[0].read_text(encoding="utf-8")


# ------------------------------- saving onto the session's own files (R2)


@pytest.mark.parametrize("name", ["live-session.wav", ".recording"])
def test_transcript_save_cannot_replace_capture_or_its_lock(tmp_path, monkeypatch, name):
    session, transcriber = _spoken_session(tmp_path)
    app = _make_app(session, transcriber, tmp_path)
    _run_stop(app)
    target = Path(session.work_dir) / name
    errors = []
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: errors.append(kw))
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    assert not live_tab._save(app)
    assert app._live_held and errors
    live_tab._clear(app)
    assert target.stat().st_size > 0
    assert Path(session.recording_path).read_bytes().startswith(b"RIFF")


def test_transcript_save_does_not_replace_another_windows_journal(tmp_path, monkeypatch):
    session, transcriber = _spoken_session(tmp_path)
    owner = _make_app(session, transcriber, tmp_path)
    _run_stop(owner)
    other = _make_app(None, None, tmp_path)
    other.live_lines = ["different interview"]
    target = Path(session.journal_path)
    before = target.read_bytes()
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: None)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    assert not live_tab._save(other)
    assert live_tab.has_unsaved_transcript(other)
    assert target.read_bytes() == before
    other.app_config["download_folder"] = session.work_dir
    assert not live_tab.autosave_unsaved_transcript(other)
    assert not list(target.parent.glob("live-transcript-*.txt"))
    live_tab._clear(owner)


def test_saving_onto_the_journal_itself_never_deletes_it(tmp_path, monkeypatch):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: s.journal_path)
    assert live_tab._save(app)
    with open(s.journal_path, encoding="utf-8") as fh:
        assert "sentence-1" in fh.read(), "the saved file must survive the release"
    assert app._live_held == []


def test_saving_onto_a_hard_link_of_the_journal_never_deletes_it(tmp_path, monkeypatch):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    alias = tmp_path / "alias.txt"
    try:
        os.link(s.journal_path, alias)
    except OSError:
        pytest.skip("hard links are not available here")
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(alias))
    assert live_tab._save(app)
    assert os.path.isfile(s.journal_path) and alias.is_file()


def test_saving_inside_the_session_folder_keeps_the_saved_file(tmp_path, monkeypatch):
    s, t = _spoken_session(tmp_path)
    app = _make_app(s, t, tmp_path)
    _run_stop(app)
    target = os.path.join(s.work_dir, "my-notes.txt")
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: target)
    assert live_tab._save(app)
    with open(target, encoding="utf-8") as fh:
        assert "sentence-1" in fh.read()


# ------------------------------------------- cleanup waits for a stuck thread


def test_cleanup_outlives_the_deferral_and_runs_when_the_thread_ends(tmp_path):
    s = _plain_session(tmp_path)
    s.defer_s = 0.2
    running = {"value": True}
    s._recorder = types.SimpleNamespace(  # type: ignore[assignment]
        is_running=lambda: running["value"], last_error=None)
    s.finish_recording()
    time.sleep(0.8)  # well past the deferral: still nothing is touched
    assert os.path.isfile(s.recording_path)
    running["value"] = False  # the capture thread finally ends
    assert _wait(lambda: not os.path.exists(s.work_dir), timeout=HANG_TIMEOUT)
