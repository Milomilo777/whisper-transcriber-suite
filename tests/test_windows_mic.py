from pathlib import Path
from unittest.mock import Mock

import pytest

from app.widgets import live_tab as tab
from core import distribution, live


def test_notice_translated():
    import json
    key = "Windows is blocking the microphone — choose Open System Settings to allow access."
    for path in (Path(tab.__file__).parents[1] / "locales").glob("*.json"):
        messages = json.loads(path.read_text("utf8"))["messages"]
        assert messages["Open System Settings"] in messages[key], path


@pytest.mark.parametrize("store", [True, False])
def test_consent(monkeypatch, store):
    monkeypatch.setattr(distribution, "is_store_build", lambda: store)
    monkeypatch.setattr(distribution, "_package_family_name", lambda: "ActualFamily")
    monkeypatch.setattr(tab.sys, "platform", "win32")
    values = {}
    monkeypatch.setattr(tab, "_mic_value", lambda machine, suffix: values.get((machine, suffix)))
    for level in [(True, ""), (False, ""), (False, "ActualFamily" if store else "NonPackaged")]:
        values[level] = "Deny"
        assert tab._windows_mic_blocked()
        values[level] = "Allow"
        assert not tab._windows_mic_blocked()
    values[False, "NonPackaged" if store else "ActualFamily"] = "Deny"
    assert not tab._windows_mic_blocked()


def test_start_retry(monkeypatch):
    app = Mock(_closing=False, _live_scanning=False)
    app.live_start_btn.instate.return_value = False
    app.live_source_var.get.return_value = "mic"
    monkeypatch.setattr(tab, "_exit_in_progress", lambda app: False)
    monkeypatch.setattr(tab, "_windows_mic_blocked", Mock(side_effect=[True, False]))
    monkeypatch.setattr(live, "is_available", lambda mode: True)
    monkeypatch.setattr(tab, "_mac_mic_gate", lambda *args: True)
    monkeypatch.setattr(tab, "show_error", Mock())
    check = Mock()
    monkeypatch.setattr(tab, "_check_model_language", check)
    tab._start(app)
    assert "Windows" in app.live_status_var.set.call_args.args[0]
    tab.show_error.assert_called_once()
    check.assert_not_called()
    tab._start(app)
    check.assert_called_once()


@pytest.mark.parametrize("mode,blocked", [("mic", True), ("mic", False), ("loopback", True)])
def test_capture_failure(monkeypatch, mode, blocked):
    app = Mock(_live_draining=False, _closing=False, _live_stop_reason="")
    app.live_session.mode = mode
    app.live_session.capture_error.return_value = "raw driver error"
    app.after.side_effect = lambda delay, fn: fn()
    monkeypatch.setattr(tab, "_windows_mic_blocked", Mock(return_value=blocked))
    monkeypatch.setattr(tab, "_stop", Mock())
    monkeypatch.setattr(tab, "show_error", Mock())
    tab._check_health(app)
    denied = mode == "mic" and blocked
    assert ("Windows" in app._live_stop_reason) == denied
    status = app.live_status_var.set.call_args.args[0]
    assert "raw driver error" not in status
    advice = tab._WINDOWS_BLOCKED if denied else "Check that the audio device is connected and selected."
    assert status == f"Stopped listening: {advice}"
    assert tab.show_error.call_args.args[2] == advice
    assert tab.show_error.call_args.kwargs["detail"] == "raw driver error"
    if mode == "loopback":
        tab._windows_mic_blocked.assert_not_called()


@pytest.mark.parametrize("mode", ["mic", "loopback"])
def test_start_failed_during_load(monkeypatch, mode):
    app = Mock()
    monkeypatch.setattr(tab, "_windows_mic_blocked", Mock(return_value=True))
    monkeypatch.setattr(tab, "_set_running", Mock())
    monkeypatch.setattr(tab, "show_error", Mock())
    tab._start_failed(app, OSError("driver"), mode)
    assert ("Windows" in tab.show_error.call_args.args[2]) == (mode == "mic")
    assert tab.show_error.call_args.kwargs["detail"] == "driver"


def test_unavailable_identity(monkeypatch):
    monkeypatch.setattr(tab.sys, "platform", "win32")
    monkeypatch.setattr(tab, "_mic_value", lambda machine, suffix: None)
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    monkeypatch.setattr(distribution, "_package_family_name", Mock(side_effect=OSError))
    assert not tab._windows_mic_blocked()


def test_read_consent(monkeypatch):
    from unittest.mock import MagicMock

    reg = MagicMock()
    monkeypatch.setitem(tab.sys.modules, "winreg", reg)
    reg.QueryValueEx.return_value = ("Deny", reg.REG_SZ)
    assert tab._mic_value(False, "NonPackaged") == "Deny"
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    reg.OpenKey.assert_called_once_with(reg.HKEY_CURRENT_USER, path + r"\NonPackaged")
    reg.QueryValueEx.assert_called_once_with(reg.OpenKey.return_value.__enter__.return_value, "Value")
    reg.QueryValueEx.return_value = ("Deny", reg.REG_BINARY)
    assert tab._mic_value(True, "") is None
    reg.OpenKey.assert_called_with(reg.HKEY_LOCAL_MACHINE, path)
    reg.OpenKey.side_effect = PermissionError
    assert tab._mic_value(False, "") is None
