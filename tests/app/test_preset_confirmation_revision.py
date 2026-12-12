"""Answering a pending question should only affect the preset it described."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import presets


@pytest.mark.parametrize("action", ["_delete", "_save"])
def test_confirmed_change_does_not_erase_an_intervening_save(tmp_path, monkeypatch, action):
    first = presets.PresetStore(tmp_path / "presets.json")
    other = presets.PresetStore(first.path)
    first.save("Interview", {"initial_prompt": "Original"})
    revised = {"initial_prompt": "New terminology"}
    dialog = SimpleNamespace(
        store=first, app=object(), name_var=Mock(), details_var=Mock(),
        _refresh=Mock(), _show_details=Mock(), _error=Mock(),
    )
    dialog.name_var.get.return_value = "Interview"
    monkeypatch.setattr(presets, "current_settings", lambda app: {"initial_prompt": "From A"})

    prompt = Mock(side_effect=[True, False])

    def answer(*args, **kwargs):
        if prompt.call_count == 0:
            other.save("Interview", revised, replace=True)
        return prompt(*args, **kwargs)

    monkeypatch.setattr(presets.messagebox, "askyesno", answer)
    getattr(presets.PresetsDialog, action)(dialog)
    assert prompt.called
    assert other.load().get("Interview") == revised
