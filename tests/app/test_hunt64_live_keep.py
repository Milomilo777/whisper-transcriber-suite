"""Changing an enabled Keep checkbox while the last sentence drains."""
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import config, live
from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize("initial", [False, True])
@pytest.mark.parametrize("drop_callback", [False, True])
def test_keep_change_during_drain_applies_to_the_take(tmp_path, monkeypatch, initial, drop_callback):
    session = live.LiveSession(lambda path: "last sentence", str(tmp_path / "run"),
                               keep_recording=initial)
    pcm = b"\x00\x10" * 16000
    session.recording_path = live.write_wav(str(tmp_path / "run/live-session.wav"), pcm, 16000)
    session._on_frames(pcm, 16000)
    posted = []
    (tmp_path / "out").mkdir()
    app = SimpleNamespace(
        app_config={"live_keep_recording": initial, "download_folder": str(tmp_path / "out")}, log=Mock(),
        live_session=session, live_transcriber=None, live_lines=[],
        live_stop_btn=Mock(), live_status_var=Mock(), live_keep_var=Mock(),
        _live_saved_count=0, _live_held=[], post_to_main=posted.append, after=Mock(),
    )
    app.live_keep_var.get.return_value = initial
    monkeypatch.setattr(config, "save_config", Mock())
    monkeypatch.setattr(live_tab, "_set_running", lambda *a: None)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename",
                        lambda **kw: str(tmp_path / "saved.txt"))

    waiting = threading.Event()
    resume = threading.Event()
    stop_threads = []
    wait_drained = session.wait_drained

    def drain():
        stop_threads.append(threading.current_thread())
        waiting.set()
        if resume.wait(HANG_TIMEOUT):
            session._consume()
        return wait_drained()

    monkeypatch.setattr(session, "wait_drained", drain)
    live_tab._stop(app)
    try:
        assert waiting.wait(HANG_TIMEOUT) and session.pending_chunks() == 1
        app.live_keep_var.get.return_value = not initial
        live_tab._on_keep_toggled(app)
        assert app.app_config["live_keep_recording"] is not initial
    finally:
        resume.set()
        for thread in stop_threads:
            thread.join(timeout=HANG_TIMEOUT)
    if drop_callback:
        app.after.call_args.args[1]()
    else:
        for callback in posted:
            callback()
    assert app.live_session is None and app.live_lines == ["last sentence"]
    assert live_tab._save(app)
    for thread in getattr(app, "_live_deliveries", []):
        thread.join(HANG_TIMEOUT)
    assert not Path(session.recording_path).exists()  # a kept take leaves the cache too
    assert len(list((tmp_path / "out").iterdir())) == app.live_keep_var.get()
