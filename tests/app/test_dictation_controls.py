"""Exercise the Windows controls with Tk, no native input or microphone."""
from unittest.mock import Mock

from app.widgets import dictation_controls
from tests.app.test_live_tab import app, built, root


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
    assert app.live_start_btn.instate(["disabled"])
    session.thread.is_alive = Mock(return_value=True)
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
    assert "134" in app.live_status_var.get()
    controls.check.invoke()
    assert session.stop.is_set()
    session.thread.is_alive.return_value = False
    controls.poll()
    assert app.live_start_btn.instate(["!disabled"])
    assert controls.session is None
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
