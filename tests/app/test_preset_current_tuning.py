"""Hidden tuning is live at dispatch and should be equally live in Save current."""

from app.dialogs.presets import current_settings
from core import config, task_settings
from core.presets import PresetStore
from core.task import TranscriptionTask
from tests.app.test_presets_dialog import host


def test_saved_bundle_matches_the_task_after_editing_tuning(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    config.save_config({"batch_size": 8, "vad_window_s": 30})
    app = host()
    app.app_config = config.load_config(fetch_online=False)
    app.transcribe_lang_var.get.return_value = "Auto"
    changed = {"batch_size": 4, "vad_window_s": 15}
    config.update_config(lambda data: data.update(changed))
    task = TranscriptionTask(str(tmp_path / "sample.wav"))
    task_settings.stamp(task, app.app_config)
    assert {key: task.task_settings[key] for key in changed} == changed

    store = PresetStore(tmp_path / "presets.json")
    store.save("Working", current_settings(app))
    saved = store.load()["Working"]
    assert {key: saved[key] for key in changed} == changed
