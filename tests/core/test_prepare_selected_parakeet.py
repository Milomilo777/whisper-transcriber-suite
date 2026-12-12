"""Prepare should target the entry that the user is looking at."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.dialogs.advanced import AdvancedDialog
from core import _threads, config
from core.backends import nvidia_asr


def test_prepare_uses_current_parakeet_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    saved = config.load_config(fetch_online=False)
    config.save_config(saved)
    selected = tmp_path / "local-model"
    selected.mkdir()
    dialog = SimpleNamespace(
        app=SimpleNamespace(app_config=saved, log_threadsafe=Mock()),
        _nvidia_model_id=SimpleNamespace(get=lambda: str(selected)),
    )
    seen = []

    def capture_load(backend, **kwargs):
        backend._read_config()
        seen.append(backend._model_id)
        return True

    monkeypatch.setattr(nvidia_asr, "load_config", lambda: config.load_config(fetch_online=False))
    monkeypatch.setattr(nvidia_asr.NvidiaAsrBackend, "load", capture_load)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    AdvancedDialog._prepare_nvidia_asr_model(dialog)
    assert seen == [str(selected)]
