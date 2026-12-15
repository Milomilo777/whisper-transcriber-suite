"""Drive the recovery controls without a display, microphone or worker."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import live, recording_recovery


@pytest.mark.parametrize("error", [PermissionError("access denied"), OSError("disk full")])
def test_reference_folder_failure_is_reported_before_capture(monkeypatch, error):
    from app import mac_permissions
    from app.widgets import voice_clone_tab
    from core import recorder, voice_clone

    app = SimpleNamespace(
        app_config={live_tab._MAC_NOTICE_KEY: True},
        vc_samples=[], vc_recorder=None, vc_busy=False, vc_confirm_open=False,
    )
    monkeypatch.setattr(mac_permissions, "microphone_status", lambda: mac_permissions.AUTHORIZED)
    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(voice_clone, "session_work_dir", Mock(side_effect=error))
    start = Mock()
    notify = Mock()
    monkeypatch.setattr(recorder.Recorder, "start", start)
    monkeypatch.setattr(voice_clone_tab, "show_error", notify)
    voice_clone_tab._record_sample(app)
    start.assert_not_called()
    notify.assert_called_once_with(app, "Could not start recording", str(error))
    assert app.vc_recorder is None


@pytest.mark.parametrize("timed_out", [False, True])
def test_quit_or_late_reference_stop_preserves_the_undelivered_take(tmp_path, timed_out, monkeypatch):
    from app.widgets import voice_clone_tab
    from core.recorder import Recorder

    path = tmp_path / "voice_clone" / "take" / "sample_1.wav"
    capture = Recorder(str(path), recover_reference=True)
    with capture._open_wave(16000) as stream:
        stream.writeframes(b"\x01\x02" * 16000)
    app = SimpleNamespace(vc_recorder=capture, vc_recording_stopping=False)
    if timed_out:
        callbacks = []
        app.vc_busy = True
        app.after = lambda ms, fn: callbacks.append(fn) or "pending"
        monkeypatch.setattr(voice_clone_tab, "_sync_lock", lambda app: None)
        capture._thread = SimpleNamespace(is_alive=lambda: True, join=lambda **kwargs: None)
        capture.stop(timeout=0)
        voice_clone_tab._poll_recording_stop(app, capture)
        assert not recording_recovery.find_recordings(tmp_path)
        capture._thread = None
        callbacks.pop()()
    else:
        voice_clone_tab.stop_voice_clone_worker(app)
    assert app.vc_recorder is None
    saved, = recording_recovery.find_recordings(tmp_path)
    assert saved.seconds == 1 and saved.folder == path.parent


class Widget:
    def __init__(self, *args, **options):
        self.options = options
        self.index = -1
        self.visible = False

    def grid(self, **options):
        self.visible = True

    def grid_remove(self):
        self.visible = False

    def columnconfigure(self, *args, **options):
        pass

    def bind(self, event, callback, **kwargs):
        self.options[event] = callback

    def configure(self, **options):
        self.options.update(options)

    def current(self, index=None):
        if index is not None:
            self.index = index
        return self.index


@pytest.fixture
def panel(tmp_path, monkeypatch):
    from core import config

    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path)
    for name in ("LabelFrame", "Combobox", "Button", "Label"):
        monkeypatch.setattr(live_tab.ttk, name, Widget)
    actions = []
    parent = Widget()
    app = SimpleNamespace(
        _open_folder=lambda folder: actions.append(("folder", folder)),
        _open_recent=lambda path: actions.append(("files", [path])),
        fv=SimpleNamespace(get=lambda: ""), _folder_watcher=None,
        after=lambda _delay, callback: callback(), log=Mock(),
        post_to_main=lambda _callback: None,  # simulate a full callback queue
    )
    monkeypatch.setattr(live_tab, "show_error", lambda *args, **kw: actions.append(("error", kw)))
    monkeypatch.setattr(live_tab.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(live_tab, "_recovery_thread", lambda work: work())
    view = live_tab._InterruptedRecordings(app, parent)
    return view, parent.options["<Map>"], actions


def test_live_tab_shows_date_duration_and_transcript_before_start(tmp_path, panel):
    view, show, actions = panel
    folder = tmp_path / "live" / "one"
    folder.mkdir(parents=True)
    path = folder / "live-session.wav"
    lease = recording_recovery.CaptureLease(path)
    live.write_wav(str(path), b"\x01\x02" * 24000, 16000)
    (folder / live.JOURNAL_NAME).write_bytes(b"finished\n")
    show(None)
    assert not view.frame.visible
    lease.release()
    show(None)
    assert view.frame.visible
    label, = view.picker.options["values"]
    assert "0:00:01.5" in label and "Transcript" in label and "-" in label
    assert not actions
    view.open_btn.options["command"]()
    assert actions == [("folder", str(folder))]
    view.copy_btn.options["command"]()
    kind, files = actions[-1]
    assert kind == "files" and len(files) == 1
    copied = Path(files[0])
    assert copied.parent == tmp_path and copied.read_bytes() == path.read_bytes()
    assert (folder / live.JOURNAL_NAME).read_bytes() == b"finished\n"


def test_text_only_still_opens_the_folder(tmp_path, panel):
    view, show, actions = panel
    folder = tmp_path / "live" / "text"
    folder.mkdir(parents=True)
    recording_recovery.CaptureLease(folder / "live-session.wav").release()
    (folder / live.JOURNAL_NAME).write_bytes(b"kept\n")
    show(None)
    assert view.copy_btn.options["state"] == "disabled"
    view.open_btn.options["command"]()
    assert actions == [("folder", str(folder))]


def test_capture_error_does_not_promise_that_missing_audio_survived():
    session = SimpleNamespace(incomplete_reason="recording interrupted")
    assert live_tab._incomplete_note(session) == " (recording interrupted)"


def test_legacy_journal_is_reported_on_open_without_starting_capture(tmp_path, panel):
    from app import i18n

    view, show, actions = panel
    old = tmp_path / "live" / "old"
    old.mkdir(parents=True)
    (old / live.JOURNAL_NAME).write_bytes(b"earlier words\n")
    language = i18n.current_language()
    try:
        i18n.set_language(i18n.PSEUDO_LOCALE)
        show(None)
        line = view.app.log.call_args.args[0]
        assert str(old) in line and live_tab._("Live transcript") in line
    finally:
        i18n.set_language(language)
    assert not view.frame.visible and not actions


def test_unreadable_root_does_not_hide_other_takes_or_look_empty(tmp_path, panel, monkeypatch):
    view, show, actions = panel
    (tmp_path / "voice_clone").mkdir()
    original = Path.iterdir

    def fail_voice(path):
        if path.name == "voice_clone":
            raise PermissionError("denied")
        return original(path)

    with monkeypatch.context() as disk:
        disk.setattr(Path, "iterdir", fail_voice)
        show(None)
        assert view.frame.visible and view.warning.visible and not view.open_btn.visible
        folder = tmp_path / "live" / "text"
        folder.mkdir(parents=True)
        recording_recovery.CaptureLease(folder / "live-session.wav").release()
        (folder / live.JOURNAL_NAME).write_bytes(b"kept\n")
        show(None)
        assert view.warning.visible and view.open_btn.visible
        view._open()
        assert actions == [("folder", str(folder))]
    show(None)
    assert not view.warning.visible and view.open_btn.visible


def test_refresh_keeps_the_selected_take(tmp_path, panel):
    view, show, _ = panel
    for name in ("first", "second"):
        folder = tmp_path / "live" / name
        folder.mkdir(parents=True)
        recording_recovery.CaptureLease(folder / "live-session.wav").release()
        (folder / live.JOURNAL_NAME).write_bytes(b"kept\n")
    show(None)
    view.picker.current(1)
    chosen = view._selected()
    show(None)
    assert view._selected() == chosen


def test_invalid_file_date_does_not_block_display_or_copy(tmp_path, panel):
    view, show, actions = panel
    folder = tmp_path / "live" / "audio"
    folder.mkdir(parents=True)
    audio = folder / "live-session.wav"
    recording_recovery.CaptureLease(audio).release()
    live.write_wav(str(audio), b"\x01\x02" * 80, 16000)
    show(None)
    view._show([replace(view.items[0], started=1e24)])
    assert "—" in view.picker.options["values"][0]
    view._copy()
    assert actions == [("files", [str(tmp_path / "recording.wav")])]


@pytest.mark.parametrize("confirm", [False, True])
def test_watched_destination_requires_confirmation_before_publishing(tmp_path, panel, monkeypatch, confirm):
    view, show, actions = panel
    folder = tmp_path / "live" / "audio"
    folder.mkdir(parents=True)
    audio = folder / "live-session.wav"
    recording_recovery.CaptureLease(audio).release()
    live.write_wav(str(audio), b"\x01\x02" * 80, 16000)
    view.app._folder_watcher = SimpleNamespace(folder=str(tmp_path), is_running=lambda: True)
    prompts = []

    def ask(title, message, **kwargs):
        assert not list(tmp_path.glob("*.wav"))
        assert "transcribed automatically" in message and "Save the copy?" in message
        assert kwargs["default"] == "no"
        prompts.append(message)
        return confirm

    monkeypatch.setattr("tkinter.messagebox.askyesno", ask)
    show(None)
    view._copy()
    assert len(prompts) == 1 and str(tmp_path) in prompts[0]
    assert bool(list(tmp_path.glob("*.wav"))) == confirm
    assert not actions  # The watcher handles a confirmed copy.


def test_slow_copy_does_not_replace_a_new_transcribe_input(tmp_path, panel, monkeypatch):
    view, show, actions = panel
    folder = tmp_path / "live" / "audio"
    folder.mkdir(parents=True)
    audio = folder / "live-session.wav"
    recording_recovery.CaptureLease(audio).release()
    live.write_wav(str(audio), b"\x01\x02" * 80, 16000)
    show(None)
    callbacks = []
    pending = []
    view.app.after = lambda _delay, fn: callbacks.append(fn)
    monkeypatch.setattr(live_tab, "_recovery_thread", pending.append)
    view._copy()
    view.app.fv.get = lambda: "another interview.wav"
    pending.pop()()
    callbacks.pop()()
    saved, = tmp_path.glob("*.wav")
    assert str(saved) in view.app.log.call_args.args[0]
    assert not actions and not view.busy


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_or_inaccessible_destination_never_stages_a_job(tmp_path, panel, monkeypatch, cancel):
    view, show, actions = panel
    folder = tmp_path / "live" / "audio"
    folder.mkdir(parents=True)
    path = folder / "live-session.wav"
    recording_recovery.CaptureLease(path).release()
    live.write_wav(str(path), b"\x01\x02" * 80, 16000)
    show(None)
    monkeypatch.setattr(live_tab.filedialog, "askdirectory",
                        lambda **kw: "" if cancel else str(tmp_path / "missing"))
    view.copy_btn.options["command"]()
    assert [a[0] for a in actions] == ([] if cancel else ["error"])
    assert path.is_file() and view.copy_btn.options["state"] == "normal"


def test_scan_survives_a_dropped_callback_and_worker_launch_failure(panel, monkeypatch):
    view, show, _ = panel
    callbacks = []
    work = []
    view.app.after = lambda _delay, fn: callbacks.append(fn)
    monkeypatch.setattr(live_tab, "_recovery_thread", work.append)
    show(None)
    assert view.busy
    callbacks.pop()()
    work.pop()()
    callbacks.pop()()
    assert not view.busy and not callbacks

    def no_thread(_work):
        raise RuntimeError("thread limit")

    monkeypatch.setattr(live_tab, "_recovery_thread", no_thread)
    show(None)
    assert not view.busy and not callbacks
