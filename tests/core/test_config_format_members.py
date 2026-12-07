"""Malformed format entries must not block recovery through Advanced settings."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import config


def test_sponsorblock_keeps_valid_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sponsorblock_categories": ["sponsor", {}, ["intro"], 3]}),
                    encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    assert set(loaded["sponsorblock_categories"]) == {"sponsor"}


@pytest.mark.parametrize("legacy", [False, True])
def test_unmounted_hub_uses_local_models_without_changing_saved_paths(tmp_path, monkeypatch, legacy):
    from core import hub

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    fallback = tmp_path / "cache" / "models"
    monkeypatch.setattr(hub, "default_hub_folder", lambda: fallback)
    missing = "Q:/ExternalModels"
    monkeypatch.setattr(config, "_drive_is_mounted", lambda path: not Path(path).is_relative_to(missing))
    local = ({"model_path": f"{missing}/models--Systran--faster-whisper-tiny"}
             if legacy else {"hub_folder": missing})
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(local), encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    assert Path(loaded["hub_folder"]) == fallback
    assert Path(loaded["model_path"]).is_relative_to(fallback)
    loaded["theme"] = "dark"
    config.save_config(loaded)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert {key: saved[key] for key in local} == local
    monkeypatch.setattr(config, "_drive_is_mounted", lambda path: True)
    remounted = config.load_config(fetch_online=False)
    assert Path(remounted["model_path"]).is_relative_to(Path(missing))


@pytest.mark.parametrize("invalid", [{}, ["json"], None, True, 1])
def test_loaded_formats_keep_valid_choices_and_reject_nested_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, invalid: object,
) -> None:
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps({"output_formats": ["vtt", invalid], "theme": "dark"})
    path.write_text(original, encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    assert loaded["output_formats"] == ["vtt"]
    assert loaded["theme"] == "dark"
    # Advanced settings builds a set from the loaded formats.
    assert set(loaded["output_formats"]) == {"vtt"}
    assert path.read_text(encoding="utf-8") == original


def test_entirely_malformed_formats_use_independent_default_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"output_formats": [{}]}', encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    assert loaded["output_formats"] == config.DEFAULT_CONFIG["output_formats"]
    assert loaded["output_formats"] is not config.DEFAULT_CONFIG["output_formats"]


@pytest.mark.parametrize("formats", [[], ["future_format", "vtt", "txt"]])
def test_valid_format_strings_keep_order_and_empty_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, formats: list[str],
) -> None:
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"output_formats": formats}), encoding="utf-8")
    assert config.load_config(fetch_online=False)["output_formats"] == formats


def test_normal_save_persists_format_repair_and_preserves_other_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"output_formats": ["vtt", {}], "theme": "dark",
                                "telemetry_opt_in": False}), encoding="utf-8")
    loaded = config.load_config(fetch_online=False)
    config.save_config(loaded)
    reloaded = config.load_config(fetch_online=False)
    assert reloaded["output_formats"] == ["vtt"]
    assert reloaded["theme"] == "dark"
    assert reloaded["telemetry_opt_in"] is False
    assert json.loads(path.read_text(encoding="utf-8"))["output_formats"] == ["vtt"]
