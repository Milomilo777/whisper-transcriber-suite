"""Check where the Advanced whisper.cpp button sends a new download."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.dialogs.advanced import AdvancedDialog
from core import _threads, config
from core.backends import whisper_cpp


def test_cpp_button_uses_the_saved_model_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    hub = tmp_path / "roomy"
    hub.mkdir()
    settings = config.load_config(fetch_online=False)
    settings["hub_folder"] = str(hub)
    config.save_config(settings)
    dialog = SimpleNamespace(app=SimpleNamespace(app_config=settings, log_threadsafe=Mock(), post_to_main=Mock()))
    targets = []

    def capture(*, dest=None, **kwargs):
        target = Path(dest) if dest is not None else whisper_cpp.default_model_path()
        targets.append(target)
        return str(target)

    monkeypatch.setattr(_threads, "safe_thread", lambda fn, **kwargs: fn())
    monkeypatch.setattr(whisper_cpp, "download_default_model", capture)
    AdvancedDialog._download_whisper_cpp_model(dialog)

    assert len(targets) == 1 and hub in targets[0].parents
    assert whisper_cpp.default_model_path() == targets[0]

    old = config.user_cache_dir() / "whisper_cpp" / whisper_cpp.DEFAULT_MODEL_NAME
    old.parent.mkdir(parents=True, exist_ok=True)
    old.touch()
    assert whisper_cpp.model_path_for_load() == old
    monkeypatch.setattr(whisper_cpp, "DEFAULT_MODEL_SIZE_BYTES", 4)
    old.write_bytes(b"done")
    assert whisper_cpp.default_model_present()
    targets[0].parent.mkdir(parents=True, exist_ok=True)
    targets[0].touch()
    assert whisper_cpp.model_path_for_load() == targets[0]
    assert not whisper_cpp.default_model_present()
