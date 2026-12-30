"""Exercise the Windows controls with Tk, no native input or microphone."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.services import dictation, dictation_win
from app.widgets import dictation_controls, live_tab
from tests.app.test_live_tab import app, built, root
from core.config import DEFAULT_CONFIG


@pytest.fixture
def exit_app(monkeypatch):
    mic = dictation.Microphone(None, None)
    mic.rate, mic.stream = 16000, Mock(active=True)
    session = dictation.Session(120, mic, Mock(), dict(listen="listen", busy="busy"))
    controls = SimpleNamespace(session=session, unsent={}, close=session.stop.set)
    ask = Mock(return_value=False)
    monkeypatch.setattr("tkinter.messagebox.askyesno", ask)
    return SimpleNamespace(dictation=controls, live_lines=[], ask=ask)


@pytest.mark.parametrize("sent", [False, True])
def test_exit_silent_without_unfinished_dictation(exit_app, sent):
    if sent:
        exit_app.dictation.session.events.put(("text", "sent"))
        exit_app.dictation.session.events.put(("ready", 128))
    assert live_tab.save_before_exit(exit_app)
    exit_app.ask.assert_not_called()


@pytest.mark.parametrize("state", ["hold", "queued", "decoding", "unpolled", "unsent"])
def test_exit_decline_preserves_dictation(exit_app, state):
    controls = exit_app.dictation
    session = controls.session
    if state == "hold":
        session.mic.start()
    elif state in ("queued", "decoding"):
        session._jobs.put((dictation_win.Target(None, -1), b"ab"))
        if state == "decoding":
            session._jobs.get_nowait()
    elif state == "unpolled":
        session.events.put(("unsent", (1, "می‌روم")))
    else:
        controls.unsent[1] = "می‌روم"
    assert not live_tab.save_before_exit(exit_app)
    exit_app.ask.assert_called_once()
    assert not session.stop.is_set()
    assert session.events.qsize() == (state == "unpolled")
    assert controls.unsent == ({1: "می‌روم"} if state == "unsent" else {})
    exit_app.ask.return_value = True
    assert live_tab.save_before_exit(exit_app)
    assert session.stop.is_set()


@pytest.mark.parametrize("before_press", [False, True])
def test_exit_during_capture_transition(exit_app, before_press):
    session = exit_app.dictation.session
    desk, decoder = Mock(), Mock()
    desk.pump.side_effect = [(dictation_win.Target(None, 1), False), (None, False)]
    desk.held.side_effect = [True, False]
    decoder.is_running.side_effect = [True, True, False]
    session.mic.stream.start.side_effect = lambda: session.mic.receive(b"ab", 1, None, False)
    decisions = []
    if before_press:
        desk.held.side_effect = lambda: decisions.append(live_tab.save_before_exit(exit_app)) or True
    else:
        session.mic.stream.abort.side_effect = lambda: decisions.append(live_tab.save_before_exit(exit_app))
    with patch.object(dictation_win, "unlocked", return_value=True):
        session._listen(decoder, desk)
    assert decisions == [before_press]
    assert not session.stop.is_set()
    assert session.exit_pending is before_press
    assert session.mic.stream.start.called is not before_press
    assert session._jobs.empty() is before_press


def test_exit_live_cancel_leaves_idle_dictation_enabled(exit_app):
    exit_app.live_lines.append("keep")
    with patch("tkinter.messagebox.askyesnocancel", return_value=None) as save:
        assert not live_tab.save_before_exit(exit_app)
    save.assert_called_once()
    exit_app.ask.assert_not_called()
    assert not exit_app.dictation.session.stop.is_set()


def test_saved_key_and_fallback(built, app, root, monkeypatch):
    app.app_config["dictation_key"] = "Scroll Lock"
    controls = dictation_controls.Controls(app, root)
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    controls.check.invoke()
    session = controls.session
    assert session.vk == 0x91
    session.thread.is_alive = Mock(return_value=True)
    session.events.put(("key", 0x77))
    session.events.put(("ready", 254))
    controls.poll()
    assert controls.key.get() == "F8"
    assert "Scroll Lock" in controls.notice.cget("text")
    assert app.live_status_var.get() == "Hold F8 and speak. The text appears at your cursor."
    assert app.app_config["dictation_key"] == "Scroll Lock"
    session.thread.is_alive.return_value = False
    controls.poll()
    assert controls.key.get() == "Scroll Lock"
    assert not controls.notice.cget("text")
    controls.check.invoke()
    controls.session.events.put(("error", "key"))
    controls.poll()
    assert "Scroll Lock" in app.live_status_var.get()


def test_new_and_invalid_key_default(app, root):
    assert DEFAULT_CONFIG["dictation_key"] == "F9"
    app.app_config["dictation_key"] = "unknown"
    assert dictation_controls.Controls(app, root).key.get() == "F9"


def test_switch(built, app, root, monkeypatch):
    from app.services.dictation import Session

    controls = getattr(app, "dictation", None) or dictation_controls.Controls(app, root)
    assert not controls.enabled.get()
    assert controls.session is None
    monkeypatch.setattr("threading.Thread.start", lambda self: None)
    app.live_source_var.set("System audio (what you hear)")
    source = app.live_source_var.get()
    app.app_config["live_keep_recording"] = True
    app.live_keep_var.set(True)
    controls.check.invoke()
    assert app.live_source_var.get() == "Microphone"
    assert not app.live_keep_var.get()
    session = controls.session
    assert isinstance(session, Session)
    assert session.vk == 0x78
    assert session.labels["reason"] == "{reason} · Copy"
    for reason in ("password", "readonly", "disabled", "rights", "own", "focus", "locked",
                   "timeout", "interrupted", "incomplete", "unsupported"):
        assert 0 < len(session.labels[reason].split()) <= 5
    assert app.live_start_btn.instate(["disabled"])
    session.thread.is_alive = Mock(return_value=True)
    session.events.put(("key", 0x78))
    session.events.put(("ready", 134))
    session.events.put(("text", "می‌روم 🙂"))
    app.clipboard_append = Mock()
    app.clipboard_clear = Mock()
    session.events.put(("unsent", (1, "你好")))
    session.events.put(("unsent", (2, "عربي")))
    session.events.put(("copy", 2))
    session.events.put(("text", "می‌روم 🙂"))
    controls.poll()
    app.clipboard_append.assert_called_once_with("عربي")
    session.events.put(("unsent", (3, "ภาษาไทย")))
    assert app.live_status_var.get() == "Hold F9 and speak. The text appears at your cursor."
    assert "134 MiB RAM" in controls.memory_tip()
    assert not controls.notice.cget("text")
    controls.check.invoke()
    assert session.stop.is_set()
    session.thread.is_alive.return_value = False
    controls.poll()
    assert app.live_start_btn.instate(["!disabled"])
    assert controls.session is None
    assert "134" not in controls.memory_tip()
    app.clipboard_append = Mock()
    app.clipboard_clear = Mock()
    controls.copy.invoke()
    app.clipboard_append.assert_called_once_with("می‌روم 🙂")
    assert app.live_source_var.get() == source
    assert app.live_keep_var.get()
    controls.pending.invoke()
    app.clipboard_append.assert_called_with("你好 ภาษาไทย")
    assert not controls.unsent
    assert controls.key.instate(["readonly"])
