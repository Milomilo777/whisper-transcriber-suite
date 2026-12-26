from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import live_tab as tab


def test_phones_receive_lines_even_without_caption_window():
    app = SimpleNamespace(live_lines=[], _live_captions=None, _live_phones=Mock(),
                          _live_segments=[], _live_offset=0, log=Mock())
    event = SimpleNamespace(kind="text", text="مرحبا", language="ar", start=0., end=1.)
    app.live_session = SimpleNamespace(drain_events=lambda: [event])
    tab._poll_once(app)
    app._live_phones.publish.assert_called_once_with("مرحبا", "ar")
    assert app.live_lines == ["مرحبا"]


def test_store_never_opens(monkeypatch):
    monkeypatch.setattr(tab.distribution, "is_store_build", lambda: True)
    tab._open_phones(SimpleNamespace())


def test_exit_closes_phones():
    phones = Mock()
    app = SimpleNamespace(_live_phones=phones, app_config={}, live_lines=[])
    tab.stop_live_session(app)
    phones.close.assert_called_once()


def test_new_session_does_not_publish_previous_text(monkeypatch):
    from app.widgets import live_share_window

    window = Mock()
    monkeypatch.setattr(live_share_window, "PhoneWindow", lambda app: window)
    monkeypatch.setattr(tab.distribution, "is_store_build", lambda: False)
    app = SimpleNamespace(live_session=None, _live_phones=None, _live_session_start_line=1,
                          live_lines=["previous", "ภาษาไทย"], _live_languages=["en", "th"])
    tab._open_phones(app)
    window.publish.assert_called_once_with("ภาษาไทย", "th")
    window.stopped.assert_called_once()


def test_clear_revokes_link_and_preserves_unsaved_lines():
    session, phones = Mock(), Mock()
    app = SimpleNamespace(live_session=session, _live_phones=phones, live_lines=["می‌روم"],
                          _live_session_start_line=0, log=Mock())
    tab._clear(app)
    phones.close.assert_called_once()
    phones.resume.assert_not_called()
    assert session.cleared_unsaved_text is True


@pytest.mark.parametrize("previous", [None, [], ["می‌روم", "中文"]])
def test_start_retires_previous_link_before_model_load(previous):
    phones = Mock()
    app = SimpleNamespace(_live_phones=phones, live_lines=previous or [], live_status_var=Mock())
    if previous is not None:
        app._live_session_start_line = 0
    app.live_status_var.set.side_effect = RuntimeError("before model load")
    with pytest.raises(RuntimeError, match="before model load"):
        tab._start_session(app, "mic")
    if previous is None:
        phones.resume.assert_called_once()
        phones.close.assert_not_called()
    else:
        phones.close.assert_called_once()
        phones.resume.assert_not_called()


@pytest.mark.parametrize("recording", [False, True])
def test_fresh_link_after_clear_belongs_to_the_next_or_current_take(monkeypatch, recording):
    from app.widgets import live_share_window

    fresh = Mock()
    monkeypatch.setattr(live_share_window, "PhoneWindow", lambda app: fresh)
    monkeypatch.setattr(tab.distribution, "is_store_build", lambda: False)
    app = SimpleNamespace(live_session=Mock() if recording else None, _live_phones=None,
                          live_lines=[], live_status_var=Mock(), log=Mock())
    tab._clear(app)
    tab._open_phones(app)
    app.live_session = None
    app.live_status_var.set.side_effect = RuntimeError("before model load")
    with pytest.raises(RuntimeError, match="before model load"):
        tab._start_session(app, "mic")
    if recording:
        fresh.close.assert_called_once()
        fresh.resume.assert_not_called()
    else:
        fresh.resume.assert_called_once()
        fresh.close.assert_not_called()
