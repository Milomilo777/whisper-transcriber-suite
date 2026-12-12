"""Clear must preserve a sentence that initially missed its journal write."""
import builtins
import errno
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import live_tab
from core import live


def test_clear_after_temporary_journal_failure_preserves_finished_text(tmp_path, monkeypatch):
    spoken = iter(["saved prefix", "missed sentence"])
    session = live.LiveSession(lambda path: next(spoken), str(tmp_path / "session"))
    pcm = b"\x00\x30" * 16000
    session.recording_path = live.write_wav(str(tmp_path / "session/live-session.wav"),
                                            pcm * 2, 16000)
    app = SimpleNamespace(
        live_session=session, live_transcriber=None, live_lines=[], _live_saved_count=0,
        _live_held=[], log=Mock(), live_status_var=Mock(), live_stop_btn=Mock(),
        app_config={"download_folder": str(tmp_path)}, live_keep_var=Mock(),
    )
    app.live_keep_var.get.return_value = False
    monkeypatch.setattr(live_tab, "_set_running", lambda *a: None)
    session._consume_one((1, pcm, 0.0, 16000))
    journal = Path(session.journal_path)
    original = builtins.open

    def full(path, mode="r", *args, **kwargs):
        if mode == "a" and path == session.journal_path:
            raise OSError(errno.ENOSPC, "disk full")
        return original(path, mode, *args, **kwargs)

    with monkeypatch.context() as disk:
        disk.setattr(builtins, "open", full)
        session._consume_one((2, pcm, 1.0, 16000))
        live_tab._poll_once(app)
        live_tab._clear(app)
        assert app.live_lines == ["saved prefix", "missed sentence"]

    live_tab._poll_once(app)
    assert journal.read_text(encoding="utf-8") == "saved prefix\n"
    assert app.live_lines == ["saved prefix", "missed sentence"]
    live_tab._clear(app)
    assert app.live_lines == []
    assert journal.read_text(encoding="utf-8") == "saved prefix\nmissed sentence\n"
    session.stop()
    live_tab._stopped(app, live_tab._finish_recording(session, False))
    live_tab.stop_live_session(app)
    retained = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.txt")]
    assert any("missed sentence" in text for text in retained), retained
