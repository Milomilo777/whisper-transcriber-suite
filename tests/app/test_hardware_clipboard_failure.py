"""A busy clipboard can still hold something unrelated to the diagnostics."""

import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.widgets import hardware_wizard as wizard


@pytest.mark.parametrize("failed_call", ["clipboard_clear", "clipboard_append"])
def test_copy_error_does_not_invite_pasting_old_contents(monkeypatch, failed_call):
    monkeypatch.setattr(wizard, "_", lambda text: text)
    dialog = SimpleNamespace(
        app=Mock(), status_var=Mock(), _busy=False, _set_buttons_enabled=Mock(),
        clipboard_clear=Mock(), clipboard_append=Mock(),
        _run_in_background=lambda collect, done: done("GPU report", None),
    )
    getattr(dialog, failed_call).side_effect = tk.TclError("clipboard busy")
    wizard.HardwareWizard._copy_diagnostics(dialog)
    dialog.app.log.assert_called_once_with("GPU report")
    message = dialog.status_var.set.call_args.args[0].lower()
    assert "diagnostics copied" not in message and "paste them" not in message
