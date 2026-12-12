"""Repeated Live decoding failures must survive temporary UI queue saturation."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import live_tab
from core import live


def test_decoder_failure_still_stops_capture_after_ui_catches_up(tmp_path, monkeypatch):
    decode = Mock(side_effect=RuntimeError("decoder unavailable"))
    session = live.LiveSession(decode, str(tmp_path / "session"), mode="loopback")
    session._recorder = SimpleNamespace(is_running=lambda: True, last_error=None)
    app = SimpleNamespace(
        live_session=session, live_transcriber=SimpleNamespace(is_running=lambda: True),
        log=Mock(), live_status_var=Mock(), after=Mock(),
    )
    stop = Mock()
    monkeypatch.setattr(live_tab, "_stop", stop)
    limit = session.max_consecutive_errors
    for _ in range(session.events.maxsize - limit):
        session._emit(live.LiveEvent(kind="warning", detail="behind the audio"))

    def fail(number):
        session._consume_one((number, b"\x00\x20" * 16000, number - 1.0, 16000))

    for number in range(1, limit + 1):
        fail(number)
    assert decode.call_count == limit
    assert not session.drain_events(limit=0)
    assert live_tab._poll_once(app) == 64
    stop.assert_called_once_with(app)
    while not session.events.empty():
        live_tab._poll_once(app)
        live_tab._check_health(app)
    if not stop.called:
        fail(limit + 1)
        live_tab._poll_once(app)
        live_tab._check_health(app)
    stop.assert_called_once_with(app)
