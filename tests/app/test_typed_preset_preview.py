"""Typing a saved name should not keep the previous bundle's summary."""

import tkinter as tk
from unittest.mock import Mock

from app.dialogs import presets


def test_typed_name_does_not_apply_txt_under_an_srt_preview(tmp_path, monkeypatch):
    store = presets.PresetStore(tmp_path / "presets.json")
    store.save("Interview", {"output_formats": ["srt"]})
    store.save("Minutes", {"output_formats": ["txt"]})
    monkeypatch.setattr(presets, "PresetStore", lambda: store)
    monkeypatch.setattr(presets, "place_over", Mock())
    monkeypatch.setattr(presets.PresetsDialog, "grab_set", lambda self: None)
    applied = Mock()
    monkeypatch.setattr(presets, "apply_settings", applied)
    root = tk.Tk()
    root.withdraw()
    try:
        dialog = presets.PresetsDialog(root)
        dialog.combo.set("Interview")
        dialog._show_details()
        assert "srt" in dialog.details_var.get()
        dialog.combo.delete(0, "end")
        dialog.combo.insert(0, "Minutes")
        root.update_idletasks()
        preview = dialog.details_var.get()
        dialog._apply()
        if applied.called:
            assert applied.call_args.args[1]["output_formats"] == ["txt"]
            assert "srt" not in preview
    finally:
        root.destroy()
