"""A failed hub change in Advanced must not hitch a ride on a later save."""
import errno
from types import SimpleNamespace
from unittest.mock import Mock

from app.dialogs import advanced, hub_setup
from core import config


def test_successful_folder_change_retires_workers_without_interrupting_them(tmp_path, monkeypatch):
    service = Mock()
    live = {"whisper_model": "small", "model_path": str(tmp_path / "old")}
    host = SimpleNamespace(app=SimpleNamespace(app_config=live, transcription_service=service),
                           _hub_folder_display=Mock(), _refresh_model_picker_labels=Mock())
    pending = []

    def open_picker(parent, shared, on_done):
        shared.update(hub_folder=str(tmp_path), model_path=str(tmp_path / "new"))
        pending.append(on_done)
        return SimpleNamespace(saved=True)

    monkeypatch.setattr(hub_setup, "HubSetupDialog", open_picker)
    advanced.AdvancedDialog._change_model_folder(host)
    service.restart_when_idle.assert_not_called()
    pending[0](str(tmp_path))
    pending[0](str(tmp_path))
    service.restart_when_idle.assert_called_once_with()
    service.stop_all.assert_not_called()


def test_failed_picker_change_then_cancel_keeps_previous_model_location(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    old = str(tmp_path / "original")
    custom = str(tmp_path / "custom")
    config.save_config({"hub_folder": old, "model_path": custom})
    cfg = config.load_config(fetch_online=False)
    host = SimpleNamespace(
        app=SimpleNamespace(app_config=cfg),
        _hub_folder_display=Mock(), _refresh_model_picker_labels=Mock(),
        _teardown_mousewheel=Mock(), destroy=Mock(),
        _edits=lambda: {}, _edits_at_open={},
    )
    on_ok = hub_setup.HubSetupDialog._on_ok
    pickers = []

    new_folder = tmp_path / "new"
    new_folder.mkdir()

    def open_picker(parent, shared, on_done):
        dialog = SimpleNamespace(
            _config=shared, _path_var=SimpleNamespace(get=lambda: str(new_folder)),
            _probe_writable=lambda path: True, _warn_unwritable=Mock(),
            _close=on_done, saved=False,
            _save=Mock(side_effect=OSError(errno.ENOSPC, "disk full")),
        )
        pickers.append(dialog)
        return dialog

    monkeypatch.setattr(hub_setup, "HubSetupDialog", open_picker)
    monkeypatch.setattr(hub_setup.messagebox, "showerror", Mock())
    advanced.AdvancedDialog._change_model_folder(host)
    on_ok(pickers[0])
    assert pickers[0]._save.called
    advanced.AdvancedDialog._on_close(host)
    host.destroy.assert_called_once_with()
    cfg["hotwords"] = "Example"
    config.save_config(cfg)
    reopened = config.load_config(fetch_online=False)
    assert reopened["hotwords"] == "Example"
    assert (reopened["hub_folder"], reopened["model_path"]) == (old, custom)
