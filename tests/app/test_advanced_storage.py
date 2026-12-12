"""Moving a cache must never disturb an active job or an unsaved dialog."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs.advanced import AdvancedDialog
from core import config, storage


def _dialog():
    self = AdvancedDialog.__new__(AdvancedDialog)
    self.app = SimpleNamespace(
        app_config={}, history=SimpleNamespace(claim_instance_lock=lambda: True, _instance_lock=object()),
        _jobs_active=lambda: False, _server_is_running=lambda: False,
        _refresh_model_selector=Mock(),
    )
    self._hub_folder_display = Mock()
    self._refresh_model_picker_labels = Mock()
    return self


@pytest.mark.parametrize("busy", ["_jobs_active", "_server_is_running", "live_session",
                                  "vc_busy", "_closing", "_model_question_open", "peer"])
def test_moves_require_a_single_idle_window(busy):
    dialog = _dialog()
    assert dialog._storage_ready()
    if busy == "peer":
        dialog.app.history.claim_instance_lock = lambda: False
    else:
        setattr(dialog.app, busy, (lambda: True) if busy in ("_jobs_active", "_server_is_running") else True)
    assert not dialog._storage_ready()


def test_active_package_download_blocks_move_before_merge(monkeypatch):
    from core import optional_deps

    monkeypatch.setattr(optional_deps, "wait_until_idle", lambda timeout: False)
    assert not _dialog()._storage_ready()


def test_adopt_move_preserves_unsaved_changes_and_advances_only_location_baselines(monkeypatch, tmp_path):
    from core import optional_deps

    monkeypatch.setattr(optional_deps, "activate", Mock())
    dialog = _dialog()
    old = {"hub_folder": "old", "theme": "light"}
    cfg = config.LoadedConfig(dict(old), dict(old))
    cfg["theme"] = "dark"
    dialog.app.app_config = cfg
    changes = {"storage_folder": str(tmp_path), "hub_folder": str(tmp_path / "models")}
    dialog._adopt_move(storage.MoveResult(changes, False))
    assert dialog.app.app_config is cfg and cfg["theme"] == "dark"
    assert cfg._config_baseline == {**old, **changes}
    dialog._hub_folder_display.set.assert_called_once_with(changes["hub_folder"])
    dialog.app._refresh_model_selector.assert_called_once_with()
