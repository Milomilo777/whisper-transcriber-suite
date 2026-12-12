"""Install AI model must distinguish the pinned model from a partial restore."""
from types import SimpleNamespace

from app.dialogs import advanced, transcript_viewer as tv
from core import _threads, llm


def test_install_does_not_call_truncated_default_model_ready(tmp_path, monkeypatch):
    path = tmp_path / llm.DEFAULT_MODEL_NAME
    with path.open("wb") as file:
        file.truncate(101_000_000)
    assert path.stat().st_size < llm.DEFAULT_MODEL_SIZE_BYTES

    def fail_load(self):
        raise ValueError("incomplete model")

    def no_download(*args, **kwargs):
        raise OSError("download unavailable")

    monkeypatch.setattr(llm, "default_model_path", lambda: path)
    monkeypatch.setattr(llm, "runtime_available", lambda: True)
    monkeypatch.setattr(llm.LLMRunner, "load", fail_load)
    monkeypatch.setattr(llm.urllib.request, "urlopen", no_download)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    state = SimpleNamespace(
        _llm_runner=None, _llm_runner_cache_key=None,
        _app_config=lambda: {"ai_enabled": True, "llm_provider": "local"},
    )
    runner, reason = tv.TranscriptViewer._get_llm_runner(state)
    assert runner is None and reason

    logs = []
    dialog = SimpleNamespace(app=SimpleNamespace(log_threadsafe=logs.append))
    advanced.AdvancedDialog._install_ai_model(dialog)
    assert logs
    assert not any("LLM model ready" in line for line in logs)
