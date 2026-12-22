"""The Store picker and onboarding must only lead to supported local actions."""
from __future__ import annotations

import pytest

from app.dialogs import quick_start
from app.widgets import tabs
from core import distribution


@pytest.mark.parametrize("store", [True, False])
def test_transcribe_input_and_quick_start(monkeypatch, store):
    metadata = {"download_policy": "omit"} if store else None
    monkeypatch.setattr(distribution, "_store_metadata", lambda: metadata)
    monkeypatch.setattr(tabs, "_", lambda text: text)
    kind, _ = tabs.file_ready_state("https://example.org/video")
    assert kind == ("missing" if store else "link")
    for dnd in (False, True):
        for sample in (False, True):
            assert ("link" in tabs.empty_state_headline(dnd, sample)) is not store

    assert quick_start.should_show({"quick_start_done": False}) is not store


def test_microphone_settings_are_opened_only_on_request(monkeypatch):
    from app.widgets import live_tab

    opened = []
    monkeypatch.setattr(live_tab.os, "startfile", opened.append, raising=False)
    live_tab._open_microphone_settings(None)
    assert opened == ["ms-settings:privacy-microphone"]

    def denied(_uri):
        raise PermissionError("blocked")

    errors = []
    monkeypatch.setattr(live_tab.os, "startfile", denied)
    monkeypatch.setattr(live_tab, "show_error", lambda *args, detail: errors.append(detail))
    live_tab._open_microphone_settings(None)
    assert errors == ["blocked"]


def test_store_advanced_options(monkeypatch, tmp_path):
    import tkinter as tk

    from app.dialogs import advanced
    from core.config import DEFAULT_CONFIG

    monkeypatch.setattr(distribution, "_store_metadata", lambda: {"download_policy": "omit"})
    monkeypatch.setattr(advanced.AdvancedDialog, "grab_set", lambda *_: None)
    monkeypatch.setattr(advanced, "save_config", lambda _: None)
    root = tk.Tk()
    root.withdraw()
    try:
        root.app_config = dict(DEFAULT_CONFIG, hub_folder=str(tmp_path), telemetry_opt_in=False,
                               gpu_temperature_limit_enabled=False, model_path=str(tmp_path / "tiny"))
        dialog = advanced.AdvancedDialog(root)
        assert [name for name, _ in dialog._nav_targets] == [
            "App behaviour", "Output formats", "Model & engine", "Silence & noise",
            "Watched folder", "Names and unusual words",
        ]
        assert not hasattr(dialog, "_engine_combo")
        assert not hasattr(dialog, "_move_button")
        assert "small" in dialog._model_slug_to_label
        assert not dialog._telemetry_opt_in.get()
        dialog._restore_transcription_defaults()
        dialog._telemetry_opt_in.set(True)
        dialog._save_and_close()
        assert root.app_config["telemetry_opt_in"] is True
        assert root.app_config["gpu_temperature_limit_enabled"] is False
        assert root.app_config["model_path"] == str(tmp_path / "tiny")
        assert root.app_config["transcribe_backend"] == "faster_whisper"
    finally:
        root.destroy()


@pytest.mark.parametrize("store", [True, False])
def test_copied_preset_cannot_enable_excluded_features(monkeypatch, store):
    from unittest.mock import Mock
    from app.dialogs import presets

    metadata = {"download_policy": "omit"} if store else None
    monkeypatch.setattr(distribution, "_store_metadata", lambda: metadata)
    monkeypatch.setattr(presets, "save_config", lambda _: None)
    app = Mock(app_config={"demucs_enabled": False, "diarization_enabled": False})
    app.transcription_service.active_workers.return_value = []
    presets.apply_settings(app, {"demucs_enabled": True, "diarization_enabled": True,
                                 "denoise_enabled": True})
    assert app.app_config["demucs_enabled"] is not store
    assert app.app_config["diarization_enabled"] is not store
    assert app.app_config["denoise_enabled"] is True
