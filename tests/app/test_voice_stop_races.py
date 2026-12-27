"""Voice completion and cancellation with no device, window or model."""
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.services import voice_clone_service
from app.widgets import voice_clone_tab as tab
from core import _threads, recorder, recording_recovery, voice_clone


@pytest.mark.parametrize("outcome", ["quit", "rejected", "full", "accepted", "deferred", "trimmed", "saturated"])
def test_reference_waits_for_acceptance(monkeypatch, tmp_path, outcome):
    path = tmp_path / "voice_clone" / "take" / "sample_1.wav"
    capture = recorder.Recorder(str(path), recover_reference=True)
    with capture._open_wave(16000) as stream:
        stream.writeframes(b"\x01\x02" * 16000)
    callbacks, workers = [], []
    status = SimpleNamespace(text="")
    app = SimpleNamespace(
        vc_recorder=capture, vc_recording_end=0, vc_busy=False, vc_confirm_open=False,
        vc_status_var=SimpleNamespace(set=lambda s: setattr(status, "text", s), get=lambda: status.text),
        after=lambda ms, callback: callbacks.append(callback), post_to_main=callbacks.append,
        vc_samples=["one", "two"], vc_sample_digests=["a", "b"])
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kw: workers.append(fn))
    monkeypatch.setattr(capture, "stop", lambda **kw: str(path))
    for name in ("_sync_lock", "_refresh_samples_listbox", "_reset_consent", "show_error"):
        monkeypatch.setattr(tab, name, Mock(return_value=False))
    issue = voice_clone.ReferenceIssue(str(path), "unusable", blocking=True)
    if outcome == "trimmed":
        issue = voice_clone.ReferenceIssue(str(path), "long", too_long=True)
        monkeypatch.setattr(voice_clone, "session_work_dir", lambda: str(tmp_path))
        monkeypatch.setattr(voice_clone, "trim_reference_sample",
                            lambda *args: (tmp_path / "trimmed_sample_1.wav").write_bytes(path.read_bytes()))
    monkeypatch.setattr(voice_clone, "validate_reference_sample",
                        lambda p: issue if outcome in ("rejected", "trimmed") else None)

    if outcome == "saturated":
        from queue import Queue
        from app.app import App
        app._main_thread_calls = Queue(maxsize=1)
        app._main_thread_calls.put(lambda: None)
        app.post_to_main = lambda fn: App.post_to_main(app, fn)
    tab._tick_recording(app, 0)
    if outcome == "full":
        tab._finish_adding_sample(app, "loaded", None, "c")
    workers.pop(0)()
    callbacks.pop(0)()
    while workers:
        workers.pop(0)()
    if outcome == "quit":
        tab.stop_voice_clone_worker(app)
    elif callbacks:
        app.vc_busy = outcome == "deferred"
        callbacks.pop(0)()
        if app.vc_busy:
            assert recording_recovery.has_marker(path.parent)
            monkeypatch.setattr(tab, "_set_busy", lambda a, value: setattr(a, "vc_busy", value))
            tab._finish(app)
    while workers:
        workers.pop(0)()
    assert capture._reference_lease is None
    if outcome in ("accepted", "deferred", "trimmed", "saturated"):
        accepted = tmp_path / "trimmed_sample_1.wav" if outcome == "trimmed" else path
        assert str(accepted) in app.vc_samples
        assert not recording_recovery.has_marker(path.parent)
    else:
        assert str(path) not in app.vc_samples
        if outcome == "rejected":
            assert status.text == tab._("Idle.")
        take, = recording_recovery.find_recordings(tmp_path)
        assert take.seconds == 1


@pytest.fixture
def voice(monkeypatch):
    app = MagicMock()
    app.vc_mode_radios = app.vc_design_widgets = []
    app.vc_engine_value_var.get.return_value = "omnivoice"
    app.vc_text.get.return_value = "Testing"
    app.vc_speed_var.get.return_value = 1
    app.vc_mode_var.get.return_value = "auto"
    app.vc_planning = app.vc_busy = app.vc_confirm_open = False
    app.vc_recorder = app.vc_worker = app.vc_plan = app.app_config = None
    app.vc_recording_after_id = None
    settings = dict(mode="auto", consent=False, samples=[], instruct="", language="en")
    monkeypatch.setattr(tab, "_voice_settings", lambda *args: settings)
    monkeypatch.setattr(tab, "show_error", Mock())
    return app


def test_plan_launch_failure_unlocks_voice(monkeypatch, voice):
    monkeypatch.setattr(_threads, "safe_thread", Mock(side_effect=RuntimeError("no threads")))
    tab._generate(voice)
    assert not voice.vc_busy and not voice.vc_planning and voice.vc_cancel_event is None
    voice.vc_generate_btn.configure.assert_called_with(state="normal")
    voice.vc_text.configure.assert_called_with(state="normal")
    tab.show_error.assert_called_once()


@pytest.mark.parametrize("during", ["device", "wait", "start", "cancel"])
def test_quit_during_voice_preparation(monkeypatch, voice, during):
    worker = Mock()
    monkeypatch.setattr(voice_clone_service, "VoiceCloneWorker", Mock(return_value=worker))
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr(voice_clone, "is_available", lambda: True)
    running = []
    if during == "wait":
        voice.vc_worker = Mock()
        voice.vc_worker.is_running.return_value = False
        voice.vc_worker.wait_for_exit.side_effect = lambda: tab.stop_voice_clone_worker(voice) or True

    def device():
        if during == "device":
            tab.stop_voice_clone_worker(voice)
        return "cpu"

    def start():
        if during == "cancel":
            worker.is_running.return_value = False
            tab._cancel_generate(voice)
        else:
            tab.stop_voice_clone_worker(voice)
        running.append(True)

    monkeypatch.setattr(voice_clone, "default_device", device)
    worker.start.side_effect = start
    worker.stop.side_effect = running.clear
    tab._generate_omnivoice(voice, "Testing")
    assert not running
    if during != "cancel":
        assert voice.vc_worker is None
    assert worker.start.call_count == int(during in ("start", "cancel"))
    worker.generate.assert_not_called()


def test_measure_launch_failure_keeps_confirm_usable(monkeypatch, voice):
    voice.vc_confirm_open = True
    voice.vc_plan = MagicMock()
    monkeypatch.setattr(tab, "_can_measure", lambda plan: True)
    monkeypatch.setattr(tab, "_show_confirm", Mock())
    monkeypatch.setattr(_threads, "safe_thread", Mock(side_effect=RuntimeError("no threads")))
    tab._measure_speed(voice)
    assert not voice.vc_measuring and voice.vc_cancel_event is None
    tab._show_confirm.assert_called_once_with(voice)


def test_reader_launch_failure_stops_partial_worker(monkeypatch, voice):
    worker = Mock()
    worker.start.side_effect = RuntimeError("no reader")
    monkeypatch.setattr(voice_clone_service, "VoiceCloneWorker", Mock(return_value=worker))
    voice.vc_cancel_event = None
    with pytest.raises(RuntimeError, match="no reader"):
        tab._ensure_worker(voice)
    worker.stop.assert_called_once()
