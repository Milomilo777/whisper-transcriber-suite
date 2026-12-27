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
