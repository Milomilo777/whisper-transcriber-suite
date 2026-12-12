"""A missing block after speech is different from a stream of digital zeros."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import live_tab
from core import live


def test_stalled_mic_after_speech_does_not_trigger_blocked_access_notice(tmp_path, monkeypatch):
    session = live.LiveSession(lambda path: "", str(tmp_path))
    session._recorder = SimpleNamespace(is_running=lambda: True, last_error=None)
    session._started_at = 100.0
    now = [101.0]
    monkeypatch.setattr(live, "time", SimpleNamespace(monotonic=lambda: now[0]))
    session._on_frames(b"\x00\x20" * 1024, 16000)
    now[0] += 5
    notices = []
    monkeypatch.setattr(live_tab.mac_permissions, "is_macos", lambda: True)
    monkeypatch.setattr(live_tab, "show_mic_notice", lambda app, reason: notices.append(reason))
    app = SimpleNamespace(
        live_session=session, live_status_var=Mock(), after=lambda delay, fn: fn(),
    )
    live_tab._check_health(app)
    stalled = (session.input_signal_state(), list(notices))
    session._on_frames(b"\x00\x00" * 1024, 16000)
    live_tab._check_health(app)
    assert session.input_signal_state() == "ok" and not notices
    for _ in range(80):
        now[0] += .064
        session._on_frames(b"\x00\x00" * 1024, 16000)
    assert session.input_signal_state() == "silent"
    assert stalled == ("no_audio", [])
    live_tab._check_health(app)
    assert notices == [live_tab.mac_permissions.REASON_BLOCKED]
