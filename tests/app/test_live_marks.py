"""Marks use the recording clock, even across a backlog or another take."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab as tab
from app.services.transcription_service import transcribe_command
from core import live, live_sidecar
from core.live_dual import DualSession
from tests.app.test_live_accurate import stopped, settle


@pytest.mark.parametrize("late", [True, False])
def test_mark_matches_only_this_take(tmp_path, monkeypatch, late):
    session = live.LiveSession(lambda _: "", str(tmp_path))
    session._on_frames(b"ab" * 40000, 16000)
    app = SimpleNamespace(live_session=session, live_lines=["你好"], _live_offset=10.,
                          _live_segments=[dict(start=0., end=10., text="你好")],
                          _live_session_start_line=1, live_text=None, log=Mock(), _live_saved_count=1)
    text = "می‌روم"
    session._publish_text({}, text, "fa", 0., 64000)
    if not late:
        tab._poll_once(app)
    tab._mark(app)
    session.wait_drained()
    tab._poll_once(app)
    assert session.marks == [1.]
    assert "★" in Path(session.journal_path).read_text(encoding="utf8")
    assert text in Path(session.journal_path).read_text(encoding="utf8")
    assert app.live_lines == ["你好", text]
    assert [s.get("marked") for s in app._live_segments] == [None, True]
    target = tmp_path / "گفت‌وگو.json"
    monkeypatch.setattr(tab.filedialog, "asksaveasfilename", lambda **kw: str(target))
    assert tab._save(app)
    assert json.loads(target.read_text(encoding="utf8"))[1]["marked"] is True
    app._live_draining = True
    tab._mark(app)
    assert session.marks == [1.]


def test_unmatched_dual_mark_logged(tmp_path, monkeypatch):
    session = DualSession(lambda _: "", str(tmp_path), clock=lambda: 123.5)
    session._started_at = 100.
    app = SimpleNamespace(live_session=session, live_lines=[], _live_offset=0., _live_segments=[],
                          live_status_var=Mock(), live_text=None, log=Mock())
    tab._mark(app)
    session.wait_drained()
    monkeypatch.setattr(tab, "_set_running", Mock())
    tab._stopped(app)
    assert session.marks == [22.]
    assert "22.00" in str(app.log.call_args_list)
    assert app.live_lines == []


def test_mark_crosses_queue_and_uses_nearest_interval(tmp_path, monkeypatch):
    app, session = stopped(tmp_path, monkeypatch)
    session.marks = [.7]
    app._live_offset = 600.
    tab._accurate(app)
    settle(app)
    task, = app._enqueue_checked_file.call_args.args
    assert transcribe_command(task)["live_marks"] == [.7]
    rows = [dict(start=0., end=.2, text="ไทย"), dict(start=.8, end=1., text="Việt")]
    live_sidecar.apply_marks(task.live_marks, rows)
    assert [row.get("marked") for row in rows] == [None, True]
    live_sidecar.apply_marks([.4], [])
