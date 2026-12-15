"""An explicit Apply in the older window should govern the next dispatch."""

import pytest

from app.dialogs.presets import apply_settings
from core import config, task_settings
from core.task import TranscriptionTask
from tests.app.test_presets_dialog import host


@pytest.mark.parametrize("key,first,second", [("batch_size", 8, 64), ("vad_window_s", 15, 30)])
def test_apply_restores_selected_value_after_other_window(tmp_path, monkeypatch, key, first, second):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    initial = config.load_config(fetch_online=False)
    initial[key] = first
    config.save_config(initial)

    a, b = host(), host()
    a.app_config = config.load_config(fetch_online=False)
    b.app_config = config.load_config(fetch_online=False)
    apply_settings(b, {key: second})
    assert config.load_config(fetch_online=False)[key] == second

    apply_settings(a, {key: first})
    task = TranscriptionTask(str(tmp_path / "next.wav"))
    task_settings.stamp(task, a.app_config)
    assert task.task_settings[key] == first
    assert config.load_config(fetch_online=False)[key] == first


def test_apply_without_a_merge_baseline(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    app = host()
    app.app_config = config.LoadedConfig(app.app_config)
    apply_settings(app, {"batch_size": 4})
    assert config.load_config(fetch_online=False)["batch_size"] == 4
