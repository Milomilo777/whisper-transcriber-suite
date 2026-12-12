"""Inspect the smoke script's model selection without fetching weights."""

import json
from pathlib import Path
import sys

from core import config, model_manager


def test_tiny_smoke_setup_avoids_saved_large_model_folder(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "platform/macos/pyinstaller/smoke_test_app.sh"
    body = script.read_text(encoding="utf-8").split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
    old_folder = tmp_path / "custom-large"
    old_folder.mkdir()
    settings = tmp_path / "config.json"
    settings.write_text(json.dumps({
        "model_path": str(old_folder),
        "hub_folder": str(tmp_path),
        "whisper_model": "large-v3",
        "model": model_manager.resolve_model_entry("large-v3"),
        "transcribe_backend": "faster_whisper",
    }), encoding="utf-8")
    seen = []

    def capture(cfg, **kwargs):
        seen.append((cfg["model"]["name"], Path(cfg["model_path"])))
        return "captured"

    monkeypatch.setattr(config, "config_path", lambda: str(settings))
    monkeypatch.setattr(config, "load_config", lambda **kw: config._apply_runtime_fallbacks(
        json.loads(settings.read_text(encoding="utf-8"))
    ))
    monkeypatch.setattr(model_manager, "ensure_model", capture)
    monkeypatch.setattr(sys, "argv", ["-", "tiny"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    exec(compile(body, str(script), "exec"), {})
    assert len(seen) == 1 and seen[0][0] == "faster-whisper-tiny"
    assert seen[0][1] != old_folder
    assert json.loads(settings.read_text(encoding="utf-8"))["whisper_model"] == "tiny"
