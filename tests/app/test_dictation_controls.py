"""Exercise the Windows controls with Tk, no native input or microphone."""
from unittest.mock import Mock

from app.widgets import dictation_controls
from tests.app.test_live_tab import app, built, root
from core.config import DEFAULT_CONFIG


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
