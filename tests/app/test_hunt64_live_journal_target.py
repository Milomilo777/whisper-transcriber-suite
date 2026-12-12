"""A manual Save and the ongoing journal need independent lifetimes."""
from pathlib import Path
from tkinter import messagebox
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab
from core import live


@pytest.mark.parametrize("timing", ["during_dialog", "after_save"])
def test_saving_to_active_journal_preserves_the_right_text(tmp_path, monkeypatch, timing):
    sentences = iter(["first sentence", "second sentence"])
    session = live.LiveSession(lambda path: next(sentences), str(tmp_path / "run"))
    pcm = b"\x00\x10" * 16000
    session.recording_path = live.write_wav(str(tmp_path / "run/live-session.wav"),
                                            pcm * 2, 16000)
    journal = Path(session.journal_path)
    app = SimpleNamespace(
        live_session=session, live_transcriber=None, live_lines=[], _live_saved_count=0,
        _live_held=[], log=Mock(), live_keep_var=SimpleNamespace(get=lambda: False),
        app_config={"download_folder": str(tmp_path)},
    )

    def finish(number):
        session._consume_one((number, pcm, number - 1.0, 16000))
        live_tab._poll_once(app)

    def choose(**kwargs):
        if timing == "during_dialog":
            finish(2)
            assert "second sentence" in journal.read_text(encoding="utf-8")
        return str(journal)

    finish(1)
    monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", choose)
    assert live_tab._save(app)
    assert journal.read_text(encoding="utf-8") == "first sentence\n"
    assert Path(session.journal_path) != journal
    if timing == "during_dialog":
        live_tab._clear(app)
    else:
        finish(2)
        monkeypatch.setattr(messagebox, "askyesnocancel", lambda *a, **kw: False)
        assert live_tab.save_before_exit(app) and app._live_exit_discard
    live_tab.stop_live_session(app)
    if timing == "during_dialog":
        retained = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.txt")]
        assert any("second sentence" in text for text in retained), retained
        journal.unlink()  # the user moves the exported snapshot elsewhere
        assert live.find_leftover_sessions(str(tmp_path)) == [session.work_dir]
    else:
        assert journal.read_text(encoding="utf-8") == "first sentence\n"
