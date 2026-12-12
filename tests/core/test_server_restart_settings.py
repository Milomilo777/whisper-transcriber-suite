"""An in-app web restart reuses the Python process but must refresh the engine."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("device, compute", [("cpu", "int8"), ("cuda", "float32")])
def test_restart_uses_saved_device_and_releases_previous_models(monkeypatch, device, compute):
    from core import config, model_manager, server, transcriber

    saved = {"device": device, "compute_type": compute}
    monkeypatch.setattr(config, "load_config", lambda: dict(saved))
    monkeypatch.setattr(model_manager, "ensure_model", Mock())
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(transcriber, "device", "cuda")
    monkeypatch.setattr(transcriber, "compute_type", "float16")
    monkeypatch.setattr(transcriber, "_DEVICE_DOWNGRADED", False)
    monkeypatch.setattr(transcriber, "_CUDA_BATCH_SIZE", 0)
    monkeypatch.setattr(transcriber, "MODEL", object())
    monkeypatch.setattr(transcriber, "PIPELINE", object())
    monkeypatch.setattr(transcriber, "_ALT_BACKEND", None)
    monkeypatch.setattr(transcriber, "_ALT_BACKEND_NAME", "")
    language = Mock()
    monkeypatch.setattr(transcriber, "_LM_SLOT", {"model_id": "previous", "backend": language})

    def load(_status):
        assert (transcriber.device, transcriber.compute_type) == (device, compute)
        assert transcriber.MODEL is None and transcriber.PIPELINE is None
        language.unload.assert_called_once_with()
        return True

    loader = Mock(side_effect=load)
    monkeypatch.setattr(transcriber, "load_existing_model", loader)
    server._ensure_model_loaded()
    loader.assert_called_once()


def test_restart_cannot_reload_during_a_draining_job(monkeypatch):
    from core import server, transcriber

    # A stop can time out before the previous engine call returns. Exercise the
    # exact overlap without a sleep, a real socket or an actual model load.
    loader = Mock(side_effect=AssertionError("started a second load"))
    monkeypatch.setattr(server, "_ensure_model_loaded", loader)
    monkeypatch.setattr(transcriber, "release_language_model", Mock())
    handle = server.ServerHandle()

    def decode(task, *_args):
        task.cancelled = True
        with pytest.raises(RuntimeError, match="still busy"):
            handle.start(auto_port=False)

    run = Mock(side_effect=decode)
    monkeypatch.setattr(transcriber, "transcribe", run)
    server._real_transcribe(SimpleNamespace(cancelled=False, language_model=""))
    run.assert_called_once()
    loader.assert_not_called()
    assert not handle.is_running()
