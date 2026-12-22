"""The initial Live model label must describe the effective worker request."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.widgets import audio_visualizer, live_tab
from core import hardware, live, live_model


def test_retired_model_does_not_display_tiny_and_start_large(tmp_path, monkeypatch):
    cfg = dict(hub_folder=str(tmp_path), live_model="retired-slug", whisper_model="large-v3")
    for slug in ("tiny", "large-v3"):
        settings = live_model.live_model_config(cfg, slug)
        assert settings
        folder = Path(settings["model_path"])
        folder.mkdir()
        (folder / "model.bin").write_bytes(b"installed")
    app = SimpleNamespace(app_config=cfg, post_to_main=lambda fn: fn(), log=Mock())

    def variable(value):
        var = Mock()
        var.get.return_value = value
        return var

    monkeypatch.setattr(live_tab, "tk", Mock(StringVar=variable, BooleanVar=variable))
    monkeypatch.setattr(live_tab, "ttk", Mock())
    monkeypatch.setattr(live_tab, "section_labelframe", Mock())
    monkeypatch.setattr(live_tab, "help_icon", Mock())
    for name in ("WrapRow", "wrap_to_width", "Disclosure"):
        monkeypatch.setattr(live_tab, name, Mock())
    monkeypatch.setattr(live_tab, "translated_choice_var", lambda parent, var, labels: var)
    monkeypatch.setattr(live_tab, "_configure_model_styles", Mock())
    monkeypatch.setattr(live_tab, "_rebuild_model_menu", Mock())
    monkeypatch.setattr(live_tab, "scaled", lambda parent, value: value)
    monkeypatch.setattr(live_tab.script_fonts, "use_text_font", Mock())
    monkeypatch.setattr(audio_visualizer, "AudioVisualizer", Mock())
    monkeypatch.setattr(live, "is_available", lambda mode: False)
    monkeypatch.setattr(live, "list_input_devices", lambda: [])
    monkeypatch.setattr(hardware, "detect_device_for", lambda config: ("cpu", "int8"))
    live_tab.build_live_tab(app, Mock())
    shown = live_tab._selected_live_value(app)
    assert shown == cfg["live_model"] == "tiny"
    assert live_tab._slug_downloaded(app, shown)
    request = live_tab._prepare_live_model(app, "en")
    assert (request or cfg["whisper_model"]) == shown
