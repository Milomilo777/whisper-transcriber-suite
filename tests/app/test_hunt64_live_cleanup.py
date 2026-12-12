"""Files placed in a stopped Live session's folder belong to their writers."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import live


@pytest.mark.parametrize("filename", [
    live.JOURNAL_NAME, "live-session.wav", "chunk-interview.wav", "chunk-000001.wav",
])
def test_saving_held_session_preserves_independent_file(tmp_path, monkeypatch, filename):
    work = tmp_path / "run"
    session = live.LiveSession(lambda path: "original words", str(work))
    pcm = b"\x00\x10" * 16000
    session.recording_path = live.write_wav(str(work / "live-session.wav"), pcm, 16000)
    session._consume_one((1, pcm, 0.0, 16000))
    app = SimpleNamespace(
        live_session=session, live_transcriber=None, live_lines=[], live_text=Mock(),
        live_status_var=Mock(), live_start_btn=Mock(), live_stop_btn=Mock(),
        live_source_combo=Mock(), live_lang_combo=Mock(), live_device_combo=Mock(),
        live_source_var=Mock(), live_model_btn=Mock(), live_model_dl_btn=Mock(),
        _live_saved_count=0, _live_held=[], log=Mock(),
    )
    live_tab._stopped(app, live_tab._finish_recording(session, False))
    assert app.live_lines == ["original words"] and app._live_held

    independent = tmp_path / filename
    if filename == live.JOURNAL_NAME:
        independent.write_text("correction by the editor\n", encoding="utf-8")
    else:
        live.write_wav(str(independent), b"\x00\x20" * 8000, 16000)
    expected = independent.read_bytes()
    target = independent.replace(work / filename)

    export = tmp_path / "export.txt"
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(export))
    assert live_tab._save(app)
    assert export.read_text(encoding="utf-8") == "original words\n"
    assert target.is_file() and target.read_bytes() == expected
