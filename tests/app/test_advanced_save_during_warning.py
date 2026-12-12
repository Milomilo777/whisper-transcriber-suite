"""An update timestamp must not publish an unfinished Advanced edit."""

from tkinter import messagebox
from unittest.mock import Mock

from app.app import App
from app.dialogs import advanced
from core import config, offline, updates
from tests.core.test_advanced_simplified import _V, _fake_app, _fake_dialog


def test_update_timer_during_warning_cannot_save_failed_edits(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    saved = config.load_config(fetch_online=False)
    saved.update(hotwords="original", whisper_model="large-v3", last_update_check="")
    config.save_config(saved)
    app = _fake_app(config.load_config(fetch_online=False))
    app._closing = app._quick_start_open = False
    app.after = Mock()
    app._run_update_check = Mock()
    dialog = _fake_dialog(
        app, _hotwords=_V("unsaved"), _obsidian_vault_dir=_V(str(tmp_path / "absent")),
    )
    monkeypatch.setattr(updates, "automatic_check_enabled", lambda cfg: True)
    monkeypatch.setattr(offline, "is_offline", lambda *a, **k: False)
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: App._maybe_quiet_update_check(app))
    monkeypatch.setattr(messagebox, "showerror", Mock())
    monkeypatch.setattr(advanced, "save_config", Mock(side_effect=OSError("disk full")))

    advanced.AdvancedDialog._save_and_close(dialog)

    messagebox.showerror.assert_called_once()
    assert app.app_config["hotwords"] == "original"
    reopened = config.load_config(fetch_online=False)
    assert reopened["last_update_check"]
    assert reopened["hotwords"] == "original"
