"""Regression: ModelDownloadDialog's retry path must start a *clean*
attempt.

A retry after the not-writable re-pick can arrive right after the user
clicked Cancel (that click raced the ModelDestinationNotWritable out of
ensure_model). ``_start_worker`` must clear the stale cancel_event and
re-enable the Cancel button, otherwise the retry worker sees the old
cancellation, raises DownloadCancelled immediately, and the dialog
closes having silently done nothing — with Cancel still disabled.

Bare-instance test (``__new__`` + stubbed attributes, no Tk root), same
pattern as tests/core/test_fixpack_sw2_viewer.py.
"""
from __future__ import annotations

import threading
from queue import Queue
from unittest.mock import Mock


class _FakeButton:
    def __init__(self, state: str = "disabled") -> None:
        self.state = state

    def configure(self, *, state: str) -> None:
        self.state = state


def _bare_dialog():
    from app.dialogs.model_download import ModelDownloadDialog

    dlg = ModelDownloadDialog.__new__(ModelDownloadDialog)
    dlg.cancel_event = threading.Event()  # type: ignore[attr-defined]
    dlg.done = True  # type: ignore[attr-defined]
    dlg.success = True  # type: ignore[attr-defined]
    dlg.error = "stale error"  # type: ignore[attr-defined]
    dlg.not_writable_dir = "C:/somewhere"  # type: ignore[attr-defined]
    dlg.cancel_btn = _FakeButton()  # type: ignore[attr-defined]
    dlg.status_var = Mock()
    return dlg


def test_cancel_wins_over_queued_success():
    dlg = _bare_dialog()
    dlg.events = Queue()
    dlg.events.put(("done", None))
    dlg.destroy = Mock()
    dlg.status_var = Mock()
    dlg.cancel()
    dlg._poll()
    dlg.destroy.assert_called_once()
    assert not dlg.success


def test_failed_download_thread_releases_the_modal(monkeypatch):
    from app.dialogs import model_download

    dlg = _bare_dialog()
    dlg.events = Queue()
    dlg.destroy = Mock()
    failed = Mock(side_effect=RuntimeError("cannot start thread"))
    alert = Mock()
    monkeypatch.setattr("core._threads.safe_thread", failed)
    monkeypatch.setattr(model_download.messagebox, "showerror", alert)
    dlg._start_worker()
    dlg._poll()
    assert not dlg.success and dlg.done
    alert.assert_called_once()
    dlg.destroy.assert_called_once()


def test_failed_launch_releases_model_dialog(monkeypatch):
    from queue import Queue
    from unittest.mock import Mock

    dlg = _bare_dialog()
    dlg.events = Queue()
    dlg.destroy = Mock()
    show = Mock()
    monkeypatch.setattr("app.dialogs.model_download.messagebox.showerror", show)
    monkeypatch.setattr("core._threads.safe_thread", Mock(side_effect=RuntimeError("no threads")))

    dlg._start_worker()
    dlg._poll()

    assert dlg.done and not dlg.success
    assert show.call_args.kwargs["detail"] == "no threads"
    dlg.destroy.assert_called_once_with()


def test_start_worker_clears_stale_cancel_event(monkeypatch):
    captured: dict = {}

    def _fake_safe_thread(target, *, name=None, **_kw):
        captured["target"] = target
        captured["name"] = name

    monkeypatch.setattr("core._threads.safe_thread", _fake_safe_thread)

    dlg = _bare_dialog()
    dlg.cancel_event.set()

    dlg._start_worker()

    # A fresh attempt must not inherit the previous Cancel click.
    assert not dlg.cancel_event.is_set()
    # Per-attempt state reset (existing behaviour, guarded here).
    assert dlg.done is False
    assert dlg.success is False
    assert dlg.error is None
    assert dlg.not_writable_dir is None
    # The Cancel button a previous cancel() disabled is usable again.
    assert dlg.cancel_btn.state == "normal"
    assert captured["name"] == "model-download-dialog"
    assert captured["target"] == dlg._worker


def test_cancel_event_cleared_even_without_prior_cancel(monkeypatch):
    """Normal second attempt (no Cancel clicked): clearing an already
    clear event is a no-op and nothing else regresses."""
    monkeypatch.setattr("core._threads.safe_thread", lambda *a, **kw: None)

    dlg = _bare_dialog()
    dlg.cancel_event.clear()

    dlg._start_worker()

    assert not dlg.cancel_event.is_set()
    assert dlg.done is False


class _FakeHubDialog:
    """Stands in for HubSetupDialog: commits a pick into the passed config."""

    saved = True

    def __init__(self, master, config, *, save=None, on_done=None):
        config["hub_folder"] = "C:/new/hub"
        config["model_path"] = "C:/new/hub/models/faster-whisper-large-v3"

    def wait_window(self, _dlg):
        return None


def _bare_not_writable_dialog(app_config):
    from app.dialogs.model_download import ModelDownloadDialog

    dlg = ModelDownloadDialog.__new__(ModelDownloadDialog)
    dlg.not_writable_dir = "C:/old/hub"  # type: ignore[attr-defined]
    dlg.not_writable_reason = "permission"  # type: ignore[attr-defined]
    dlg.master = type("FakeApp", (), {"app_config": app_config})()  # type: ignore[attr-defined]
    dlg.wait_window = lambda _dlg: None  # type: ignore[method-assign]
    return dlg


def test_retry_after_repick_updates_the_app_config(monkeypatch):
    """A committed hub re-pick must reach the app's in-memory config too.

    The retry worker reads a fresh load_config(), but the app's long-lived
    copy kept the old (failing) folder until restart: _model_bytes_present
    and the Live tab read it, so the next transcription asked for the
    download again and a Live download targeted the folder that just failed.
    """
    import app.dialogs.model_download as md

    monkeypatch.setattr(md.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr("app.dialogs.hub_setup.HubSetupDialog", _FakeHubDialog)

    app_config = {
        "hub_folder": "C:/old/hub",
        "model_path": "C:/old/hub/models/faster-whisper-large-v3",
    }
    dlg = _bare_not_writable_dialog(app_config)

    assert dlg._handle_not_writable("C:/old/hub") is True
    assert app_config["hub_folder"] == "C:/new/hub"
    assert app_config["model_path"] == "C:/new/hub/models/faster-whisper-large-v3"


def test_no_app_config_still_retries(monkeypatch):
    """A master without an app_config (tests, other hosts) must keep the
    retry behaviour and must not crash."""
    import app.dialogs.model_download as md

    monkeypatch.setattr(md.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr("app.dialogs.hub_setup.HubSetupDialog", _FakeHubDialog)

    dlg = _bare_not_writable_dialog(None)
    dlg.master = object()  # type: ignore[attr-defined]

    assert dlg._handle_not_writable("C:/old/hub") is True
