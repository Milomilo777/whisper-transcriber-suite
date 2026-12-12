"""A default awaiting first persistence is not a selection by this window."""
from pathlib import Path

from app.dialogs.quick_start import QuickStartChoice, apply_choice
from core import config


def test_old_profile_other_window_saving_hotwords_keeps_chosen_formats(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"theme":"dark"}', encoding="utf-8")
    first = config.load_config(fetch_online=False)
    second = config.load_config(fetch_online=False)
    assert second["output_formats"] == ["srt", "json"]
    first["output_formats"] = ["txt"]
    config.save_config(first)
    second["hotwords"] = "New terminology"
    config.save_config(second)

    reopened = config.load_config(fetch_online=False)
    assert reopened["hotwords"] == "New terminology"
    assert reopened["output_formats"] == ["txt"]


def test_skip_in_second_window_keeps_completed_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    first = config.load_config(fetch_online=False)
    second = config.load_config(fetch_online=False)
    apply_choice(first, QuickStartChoice("en", "fast", str(tmp_path)))
    config.save_config(first)
    first["output_formats"] = ["txt"]
    config.save_config(first)
    assert config.load_config(fetch_online=False)["whisper_model"] == "small"

    apply_choice(second, None)
    config.save_config(second)
    reopened = config.load_config(fetch_online=False)
    assert (reopened["whisper_model"], reopened["model"], reopened["output_formats"]) == (
        "small", first["model"], ["txt"],
    )
