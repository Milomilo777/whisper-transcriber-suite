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
    self._storage_display = Mock()
    self._default_storage_button = Mock()
    self._refresh_model_picker_labels = Mock()
    return self


@pytest.mark.parametrize("busy", ["_jobs_active", "_server_is_running", "live_session",
                                  "vc_busy", "_closing", "_model_question_open", "_live_startup",
                                  "_live_model_downloading", "vc_confirm_open", "peer"])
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


def test_reopened_dialog_sees_background_model_download(monkeypatch):
    from app.dialogs import advanced
    from core import _threads

    job = Mock()
    monkeypatch.setattr(_threads, "safe_thread", lambda *a, **kw: job)
    advanced._start_model_job(lambda: None, "llm-model-download")
    assert not _dialog()._storage_ready()
    job.is_alive.return_value = False
    assert _dialog()._storage_ready()


def test_loading_paused_and_background_jobs_block_moves(monkeypatch):
    from core import language_model_fetch, yt_dlp_update

    dialog = _dialog()
    service = dialog.app.transcription_service = Mock()
    service.active_workers.return_value = []
    service.model_load_pending.return_value = True
    assert not dialog._storage_ready()
    service.model_load_pending.return_value = False
    service.active_workers.return_value = [{"task": object()}]
    assert not dialog._storage_ready()
    service.active_workers.return_value = [{"task": None}]
    assert dialog._storage_ready()
    monkeypatch.setattr(language_model_fetch, "busy", lambda: True)
    assert not dialog._storage_ready()
    monkeypatch.setattr(language_model_fetch, "busy", lambda: False)
    monkeypatch.setattr(yt_dlp_update, "wait_while_updating", lambda timeout: False)
    assert not dialog._storage_ready()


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
    dialog._storage_display.set.assert_called_once_with(changes["storage_folder"])
    dialog.app._refresh_model_selector.assert_called_once_with()


def test_storage_reset_needs_confirmation_and_an_idle_app(monkeypatch, tmp_path):
    from tkinter import messagebox
    from core import optional_deps

    dialog = _dialog()
    dialog.app.app_config.update(storage_folder=str(tmp_path), hub_folder=str(tmp_path / "models"))
    dialog.app.transcription_service = SimpleNamespace(
        idle_workers=lambda: ["worker"], retire_worker=Mock(), model_load_pending=lambda: False,
        active_workers=lambda: [],
    )
    monkeypatch.setattr(optional_deps, "activate", Mock())
    monkeypatch.setattr(messagebox, "askyesno", Mock(side_effect=[False, True, True]))
    monkeypatch.setattr(messagebox, "showwarning", Mock())
    reset = Mock(return_value={"storage_folder": "", "hub_folder": "default"})
    monkeypatch.setattr(storage, "use_default", reset)
    dialog._use_default_storage()
    dialog.app._closing = True
    dialog._use_default_storage()
    reset.assert_not_called()
    dialog.app._closing = False
    dialog._use_default_storage()
    reset.assert_called_once()
    dialog._storage_display.set.assert_called_with("Default")
    dialog.app.transcription_service.retire_worker.assert_called_once_with("worker")


def test_move_confirmation_and_cancellation_name_the_same_private_folder(monkeypatch, tmp_path):
    from tkinter import filedialog, messagebox
    from app.dialogs import advanced, quick_start

    dialog = _dialog()
    dialog._move_button = Mock()
    dialog.app.transcription_service = SimpleNamespace(
        idle_workers=lambda: [], active_workers=lambda: [], model_load_pending=lambda: False,
    )
    monkeypatch.setattr(filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(quick_start, "probe_storage", lambda owner, folder, done: done(10**9))
    monkeypatch.setattr(messagebox, "askyesno", Mock(return_value=True))
    monkeypatch.setattr(messagebox, "showinfo", Mock())
    monkeypatch.setattr(advanced, "tk", Mock())
    monkeypatch.setattr(advanced, "ttk", Mock())
    monkeypatch.setattr(advanced, "take_grab_over", Mock())
    monkeypatch.setattr(advanced, "px", lambda value: value)
    progress = advanced.tk.Toplevel.return_value
    progress.after.side_effect = lambda delay, fn: fn()
    monkeypatch.setattr(advanced, "threading", SimpleNamespace(
        Event=advanced.threading.Event, Thread=lambda **kw: SimpleNamespace(start=kw["target"]),
    ))
    root = tmp_path / "private"
    monkeypatch.setattr(storage, "new_folder", lambda parent: root)

    def interrupted(settings, target, ready, *, cancelled):
        assert target == root and not cancelled()
        progress.protocol.call_args.args[1]()
        assert cancelled()
        raise storage.MoveCancelled()

    monkeypatch.setattr(storage, "move_files", interrupted)
    dialog._move_storage()
    question = messagebox.askyesno.call_args.args[1]
    assert "New temporary files" in question and str(root) in question
    note = messagebox.showinfo.call_args.args[1]
    assert "partial copy" in note and str(root) in note
    assert not dialog.app.app_config and not root.exists()
