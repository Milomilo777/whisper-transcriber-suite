"""Remove only the optional picture reader files from Advanced."""
from types import SimpleNamespace
import threading
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("mode", ["remove", "partial", "cancel", "thread", "process"])
def test_remove_reader(monkeypatch, tmp_path, mode):
    from contextlib import nullcontext
    from tkinter import messagebox

    import core
    from core.verified_download import exclusive_lock
    from app.dialogs.advanced import AdvancedDialog

    model, part, other = [tmp_path / name for name in ("reader.onnx", "reader.onnx.part", "notes")]
    for path in (model, part, other):
        if mode != "partial" or path != model:
            path.write_bytes(b"keep")
    lock = threading.Lock()
    monkeypatch.setattr(core, "picture_reader", SimpleNamespace(
        MODEL_LOCK=lock, model_dir=lambda: tmp_path, model_files=lambda folder: (model, part) if folder == tmp_path else (),
    ), raising=False)
    monkeypatch.setattr(messagebox, "askyesno", Mock(return_value=mode != "cancel"))
    warning = Mock()
    monkeypatch.setattr(messagebox, "showwarning", warning)
    row = Mock()
    with (lock if mode == "thread" else
          exclusive_lock(tmp_path / ".lock", "busy", strict=True) if mode == "process" else nullcontext()):
        AdvancedDialog._remove_picture_models(Mock(), row)
    removed = mode in ("remove", "partial")
    assert model.exists() == part.exists() == (not removed)
    assert row.grid_remove.called == removed
    assert warning.called == (mode in ("thread", "process"))
    assert other.read_bytes() == b"keep"
    assert not lock.locked()
