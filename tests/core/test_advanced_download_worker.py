"""A successful Advanced download must retire an incompatible ready worker."""
from types import SimpleNamespace
from unittest.mock import Mock

from app import app as desktop
from app.dialogs import advanced
from core import config
from core.model_manager import catalog_resolve_entry
from core.task import TranscriptionTask
from tests.core.test_advanced_model_change import _download_fake
from tests.core.test_worker_lifecycle_c251b import _app, _svc


def test_download_now_replaces_english_only_worker_before_french_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    cfg.update(transcribe_backend="faster_whisper", apple_silicon_engine=False,
               whisper_model="tiny.en", model=catalog_resolve_entry(cfg, "tiny.en"), model_path="")
    assert cfg["model"]
    config.save_config(cfg)
    app = _app(app_config=cfg, model_ready=True, parallel_workers=1, model_setup_running=False)
    svc = app.transcription_service = _svc(app)
    svc.start_worker(temporary=False)
    old = app.workers[0]
    old.update(svc._engine_snapshot(), ready=True)
    monkeypatch.setattr(svc, "stop_all", app.workers.clear)
    monkeypatch.setattr(svc, "retire_worker", app.workers.remove)
    recipients = []
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, msg: recipients.append(w))
    app._refresh_model_status = app._refresh_engine_status = app._refresh_accuracy_row = Mock()
    app.wait_window = Mock()
    app._engine_uses_whisper_model = lambda: True
    app._open_model_download_modal = desktop.App._open_model_download_modal.__get__(app)
    app.download_model_now = desktop.App.download_model_now.__get__(app)
    app.after = lambda ms, callback: callback()
    monkeypatch.setattr(desktop, "ModelDownloadDialog", lambda parent: SimpleNamespace(success=True))

    advanced.AdvancedDialog._download_selected_model(_download_fake(app))
    assert app.wait_window.called
    assert config.load_config(fetch_online=False)["whisper_model"] == "medium"
    assert desktop.App._confirm_english_only_model(app, language_override="fr")
    task = TranscriptionTask(str(tmp_path / "interview.wav"))
    task.language = "fr"
    app.queue.append(task)
    svc.dispatch_waiting()
    if not recipients:
        for replacement in app.workers:
            if replacement is not old:
                replacement.update(svc._engine_snapshot(), ready=True)
        svc.dispatch_waiting()
    assert len(recipients) == 1
    assert old not in recipients
