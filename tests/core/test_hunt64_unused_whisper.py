"""An independent engine must get to its own loader with an empty Whisper hub."""

from types import SimpleNamespace

import pytest

from app.app import App


@pytest.mark.parametrize("engine", ["whisper_cpp", "cloud_stt", "google_cloud_stt", "nvidia_asr"])
def test_desktop_enqueues_without_an_unused_whisper_download(tmp_path, engine):
    calls = []
    app = SimpleNamespace(
        app_config={"transcribe_backend": engine, "hub_folder": str(tmp_path)},
        model_setup_running=False,
        log=lambda message: None,
        transcription_service=SimpleNamespace(ensure_worker_ready=lambda owner: record("load", True)),
    )

    def record(action, result):
        calls.append(action)
        return result

    app._engine_uses_whisper_model = lambda: App._engine_uses_whisper_model(app)
    app._model_bytes_present = lambda: App._model_bytes_present(app)
    app._ask_model_download = lambda: record("ask", False)
    ready = App._ensure_transcribe_ready(app)
    assert calls == ["load"]
    assert ready
    assert App._server_model_agreed(app)
    assert calls == ["load"]


@pytest.mark.parametrize("engine", [
    "whisper_cpp", "cloud_stt", "google_cloud_stt", "nvidia_asr", "faster_whisper", "mlx_whisper",
])
def test_server_downloads_only_for_whisper_catalog_engines(monkeypatch, engine):
    from core import config, model_manager, server, transcriber

    calls = []
    monkeypatch.setattr(config, "load_config", lambda: {"transcribe_backend": engine})
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(model_manager, "ensure_model", lambda cfg, status_cb: calls.append("ensure"))
    monkeypatch.setattr(transcriber, "load_existing_model", lambda cb: calls.append("load") or True)
    server._ensure_model_loaded()
    expected = ["ensure", "load"] if engine in ("faster_whisper", "mlx_whisper") else ["load"]
    assert calls == expected
