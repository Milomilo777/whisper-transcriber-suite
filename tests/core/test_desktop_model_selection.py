"""The displayed local selection cannot authorize another window's cloud engine."""
from types import SimpleNamespace
from queue import Queue
from threading import Event

import pytest

from core import hub, task_settings


@pytest.mark.parametrize("other", [
    {"transcribe_backend": "cloud_stt"}, {"transcribe_backend": "google_cloud_stt"},
    {"model": {"name": "tiny.en"}}, {"model_path": "custom"}, {"hub_folder": "other"},
])
def test_worker_declines_a_different_selection(tmp_path, other):
    cfg = {"model": {"name": "small"}, "hub_folder": str(tmp_path)}
    choice = task_settings.model_selection(cfg)
    task_settings.require_model_selection(choice, dict(cfg, model_path=str(hub.model_folder_for(tmp_path, "small"))))
    with pytest.raises(RuntimeError, match="another window"):
        task_settings.require_model_selection(choice, {**cfg, **other})


def test_download_declines_a_different_engine_before_install(monkeypatch):
    from app.dialogs import model_download as dialog

    request = SimpleNamespace(_selection=task_settings.model_selection({"transcribe_backend": "faster_whisper"}),
                              cancel_event=Event(), events=Queue(), error=None)
    monkeypatch.setattr(dialog, "load_config", lambda: {"transcribe_backend": "google_cloud_stt"})
    monkeypatch.setattr(dialog, "ensure_model", lambda *args: pytest.fail("unexpected model setup"))
    dialog.ModelDownloadDialog._worker(request)
    assert request.done and not request.success and "another window" in request.error
