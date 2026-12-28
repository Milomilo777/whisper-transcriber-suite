"""Drive the countdown with real PCM and a stalled final WAV flush, without Tk."""
import threading
import time
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import voice_clone_tab as tab
from core import recorder, recording_recovery


@pytest.mark.parametrize("quit_early", [False, True])
def test_countdown_does_not_wait_for_final_sync(tmp_path, monkeypatch, quit_early):
    path = tmp_path / "voice_clone" / "take" / "sample_1.wav"
    capture = recorder.Recorder(str(path), recover_reference=True)
    stream = capture._open_wave(16000)
    frames = b"\x01\x02" * 16000
    stream.writeframes(frames)
    waiting, resume = threading.Event(), threading.Event()
    flush = recorder._flush_to_disk

    def slow_sync(file):
        waiting.set()
        resume.wait(3)
        flush(file)

    monkeypatch.setattr(recorder, "_flush_to_disk", slow_sync)
    capture._closing_at = time.monotonic()
    capture._thread = threading.Thread(target=stream.close)
    capture._thread.start()
    assert waiting.wait(2)
    callbacks, added = {}, []
    app = SimpleNamespace(vc_recorder=capture, vc_recording_end=0, vc_busy=False,
                          vc_confirm_open=False, vc_status_var=Mock(),
                          after_cancel=callbacks.pop, post_to_main=Mock())

    def after(ms, callback):
        callbacks[id(callback)] = callback
        return id(callback)

    app.after = after
    monkeypatch.setattr(tab, "_sync_lock", Mock())
    monkeypatch.setattr(tab, "_validate_and_add_sample",
                        lambda app, path: added.append((threading.current_thread(), path)))
    stop = Mock(wraps=capture.stop)
    monkeypatch.setattr(capture, "stop", stop)
    try:
        tab._tick_recording(app, 0)
        assert capture.is_running() and app.vc_recording_stopping and not added
        callbacks.pop(app.vc_recording_after_id)()
        tab._tick_recording(app, 0)
        assert len(callbacks) == 1 and app.vc_recorder is capture
        if quit_early:
            stale = callbacks[app.vc_recording_after_id]
            tab.stop_voice_clone_worker(app)
            stale()
            assert not callbacks
    finally:
        resume.set()
        capture._thread.join(3)
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if callbacks:
            callbacks.pop(app.vc_recording_after_id)()
        if capture._reference_lease is None and not callbacks:
            break
        time.sleep(.01)
    assert stop.call_count == 1 and not callbacks
    with wave.open(str(path), "rb") as saved:
        assert saved.readframes(32000) == frames
    if quit_early:
        assert not added
        take, = recording_recovery.find_recordings(tmp_path)
        assert take.seconds == 1
    else:
        assert added == [(threading.current_thread(), str(path))]
        assert app.vc_recorder is None and not app.vc_recording_stopping
        assert not recording_recovery.has_marker(path.parent)
