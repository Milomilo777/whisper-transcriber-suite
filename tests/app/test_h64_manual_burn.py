"""The only active operation can be a manual burn of a finished row."""

from unittest.mock import Mock

import pytest

from app import app as main
from core import burn_subs
from core.task import TranscriptionTask
from tests.app.test_ai_app_exit_recovery import _ExitApp, _ExitReached


def test_exit_allows_declining_loss_of_a_manual_burn(tmp_path, monkeypatch):
    app = _ExitApp()  # raises at the first attempt to enter irreversible teardown
    task = TranscriptionTask(str(tmp_path / "show.mp4"))
    task.status = "finished"
    app.queue.append(task)
    active = burn_subs._ActiveBurn(str(tmp_path / "work"), "")
    active.proc = Mock()
    active.proc.poll.return_value = None
    monkeypatch.setattr(burn_subs, "_active", [active])
    monkeypatch.setattr(main, "confirm_unsaved_viewers_before_exit", lambda *a, **kw: True)
    monkeypatch.setattr(main, "live_save_before_exit", lambda app: True)
    monkeypatch.setattr(main, "_dirty_viewers_now", lambda: [])
    monkeypatch.setattr(main, "_finish_viewer_exports", lambda app: None)
    decline = Mock(return_value=False)
    monkeypatch.setattr(main.messagebox, "askyesno", decline)

    try:
        main.App.on_exit(app)
    except _ExitReached:
        pytest.fail("Exit proceeded to stop a running manual burn without confirmation")

    decline.assert_called_once()
    assert not app._closing and not active.abandoned.is_set()
