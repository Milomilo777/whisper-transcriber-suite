"""Advanced changes on the current engine must reach the next dispatch."""
import pytest

from app.dialogs import advanced
from core import config, task_settings
from core.backends.availability import VALUE_TO_LABEL
from core.task import TranscriptionTask
from tests.core.test_advanced_model_change import _V, _advanced_fake
from tests.core.test_worker_lifecycle_c251b import _app, _svc


@pytest.mark.parametrize("engine,key,field,old,new", [
    ("google_cloud_stt", "gcloud_stt_batch_mode", "_gcloud_batch_mode", False, True),
    ("google_cloud_stt", "gcloud_stt_batch_mode", "_gcloud_batch_mode", True, False),
    ("google_cloud_stt", "gcloud_stt_bucket", "_gcloud_bucket", "first-project", "next-project"),
    ("google_cloud_stt", "gcloud_stt_diarization", "_gcloud_diarization", False, True),
    ("nvidia_asr", "nvidia_asr_model_id", "_nvidia_model_id", "models/a", "models/b"),
])
def test_next_dispatch_honors_saved_engine_options(tmp_path, monkeypatch, engine, key, field, old, new):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    cfg.update(transcribe_backend=engine, gcloud_stt_bucket="example-bucket")
    if key == "gcloud_stt_bucket":
        cfg["gcloud_stt_batch_mode"] = True
    cfg[key] = old
    config.save_config(cfg)
    app = _app(app_config=cfg, parallel_workers=1)
    svc = app.transcription_service = _svc(app)
    svc.start_worker(temporary=False)
    original = app.workers[0]
    original.update(svc._engine_snapshot(), ready=True)
    monkeypatch.setattr(svc, "stop_all", app.workers.clear)
    monkeypatch.setattr(svc, "retire_worker", app.workers.remove)
    sent = []
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, cmd: sent.append((w, cmd)))

    dialog = _advanced_fake(app, chosen_label="Current", slug_map={"Current": cfg["whisper_model"]})
    dialog._backend_display = _V(VALUE_TO_LABEL[engine])
    dialog._gcloud_bucket = _V(cfg["gcloud_stt_bucket"])
    dialog._gcloud_batch_mode = _V(cfg["gcloud_stt_batch_mode"])
    setattr(dialog, field, _V(new))
    advanced.AdvancedDialog._save_and_close(dialog)
    assert config.load_config(fetch_online=False)[key] == new

    app.queue.append(TranscriptionTask(str(tmp_path / "next.wav")))
    svc.dispatch_waiting()
    if not sent:
        for replacement in app.workers:
            if replacement is not original:
                replacement.update(svc._engine_snapshot(), ready=True)
        svc.dispatch_waiting()
    assert len(sent) == 1
    for worker, command in sent:
        if worker is original:
            received = task_settings.from_command(command.get("settings")) or {}
            assert received.get(key, old) == new
