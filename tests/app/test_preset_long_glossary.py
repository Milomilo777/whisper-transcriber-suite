"""Save current must not silently replace a preset with a partial bundle."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import presets
from core.presets import PresetStore
from tests.app.test_presets_dialog import host


@pytest.mark.parametrize("key", ["hotwords", "initial_prompt"])
def test_replace_keeps_long_text_or_reports_failure(tmp_path, monkeypatch, key):
    store = PresetStore(tmp_path / "presets.json")
    store.save("Terms", {key: "old glossary"})
    app = host()
    app.transcribe_lang_var.get.return_value = "Auto"
    text = "term " * 2000 + "X"
    app.app_config[key] = text
    dialog = SimpleNamespace(
        store=store, _entries=store.load(), app=app, name_var=Mock(),
        _refresh=Mock(), _show_details=Mock(), _error=Mock(),
    )
    dialog.name_var.get.return_value = "Terms"
    monkeypatch.setattr(presets.messagebox, "askyesno", lambda *a, **k: True)

    presets.PresetsDialog._save(dialog)

    expected = "old glossary" if dialog._error.called else text
    assert store.load()["Terms"].get(key) == expected
