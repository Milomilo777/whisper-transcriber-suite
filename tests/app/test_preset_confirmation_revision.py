"""Answering a pending question should only affect the preset it described."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import presets


@pytest.mark.parametrize("action", ["_delete", "_save"])
@pytest.mark.parametrize("before_click", [False, True])
def test_confirmed_change_does_not_erase_an_intervening_save(tmp_path, monkeypatch, action, before_click):
    first = presets.PresetStore(tmp_path / "presets.json")
    other = presets.PresetStore(first.path)
    first.save("Interview", {"initial_prompt": "Original"})
    revised = {"initial_prompt": "New terminology"}
    dialog = SimpleNamespace(
        store=first, _entries=first.load(), app=object(), name_var=Mock(), details_var=Mock(),
        _refresh=Mock(), _show_details=Mock(), _error=Mock(),
    )
    dialog.name_var.get.return_value = "Interview"
    monkeypatch.setattr(presets, "current_settings", lambda app: {"initial_prompt": "From A"})

    prompt = Mock(side_effect=[True, False])

    if before_click:
        other.save("Interview", revised, replace=True)

    def answer(*args, **kwargs):
        if not before_click and prompt.call_count == 0:
            other.save("Interview", revised, replace=True)
        return prompt(*args, **kwargs)

    monkeypatch.setattr(presets.messagebox, "askyesno", answer)
    getattr(presets.PresetsDialog, action)(dialog)
    assert prompt.called
    dialog._refresh.assert_called_once()
    dialog._error.assert_called_once()
    assert other.load().get("Interview") == revised
    show = Mock()
    monkeypatch.setattr(presets.messagebox, "showerror", show)
    presets.PresetsDialog._error(dialog, dialog._error.call_args.args[0])
    assert "presets.json" in show.call_args.args[1]
    assert presets._("The selected file changed. Choose it again.") in show.call_args.args[1]
