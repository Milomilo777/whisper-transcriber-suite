"""Parakeet loads a local model even though the backend name mentions NVIDIA."""
from unittest.mock import Mock

from app.services.transcription_service import TranscriptionService
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def test_automatic_keeps_one_local_parakeet_worker_on_cpu(monkeypatch):
    first = TranscriptionTask("first.wav")
    first.status = "running"
    app = _app(
        queue=[first, TranscriptionTask("second.wav")], parallel_workers=0,
        app_config={"transcribe_backend": "nvidia_asr", "nvidia_asr_device": "cpu"},
    )
    app.workers.append({
        "id": 1, "process": _Alive(), "ready": True, "task": first,
        "device": "cpu", "spawn_backend": "nvidia_asr",
    })
    service = TranscriptionService(app)
    spawn = Mock()
    monkeypatch.setattr(service, "start_worker", spawn)
    service.dispatch_waiting()
    spawn.assert_not_called()
