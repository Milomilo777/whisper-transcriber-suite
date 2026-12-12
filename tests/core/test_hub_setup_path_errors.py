"""Hub folder validation without a Tk root."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import hub_setup


def test_hub_keeps_old_choice_when_model_staging_name_is_too_long(tmp_path, monkeypatch):
    dialog = hub_setup.HubSetupDialog.__new__(hub_setup.HubSetupDialog)
    dialog._path_var = SimpleNamespace(get=lambda: str(tmp_path))
    dialog._config = {"hub_folder": "previous", "model_path": "custom"}
    dialog._probe_writable = Mock(return_value=True)
    dialog._chosen_path = None
    dialog._save = Mock()
    dialog._warn_unwritable = Mock()
    monkeypatch.setattr(hub_setup, "_probe_model_transfer", Mock(side_effect=OSError("too long")))
    dialog._on_ok()
    assert dialog._config == {"hub_folder": "previous", "model_path": "custom"}
    assert dialog._chosen_path is None
    dialog._warn_unwritable.assert_called_once()
    dialog._save.assert_not_called()


def test_model_probe_uses_normal_transfer_paths_and_removes_only_its_probe(tmp_path, monkeypatch):
    from pathlib import Path

    model = tmp_path / "models--Systran--faster-whisper-large-v3"
    model.mkdir()
    existing = model / "model.bin.part"
    existing.write_bytes(b"already saved")
    opened = []
    original = Path.open

    def limited(path, *args, **kwargs):
        if path.name == "payload":
            opened.append(path)
            raise OSError("long paths unavailable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", limited)
    with pytest.raises(OSError, match="long paths unavailable"):
        hub_setup._probe_model_transfer(model, windows=True)
    assert opened and opened[0].parent.parent == model
    assert list(model.iterdir()) == [existing] and existing.read_bytes() == b"already saved"


@pytest.mark.parametrize("error", [None, OSError("folder unavailable"), RuntimeError("no home directory")])
def test_hub_ok_warns_when_normalizing_path_fails(monkeypatch, error):
    raw = "invalid\x00folder" if error is None else "unavailable folder"
    dialog = hub_setup.HubSetupDialog.__new__(hub_setup.HubSetupDialog)
    dialog._path_var = SimpleNamespace(get=lambda: raw)
    dialog._config = {}
    dialog._probe_writable = Mock()
    dialog._chosen_path = None
    warning = Mock()
    monkeypatch.setattr(hub_setup.messagebox, "showwarning", warning)
    if error is not None:
        monkeypatch.setattr(hub_setup._hub, "normalise_hub_path", Mock(side_effect=error))

    dialog._on_ok()

    warning.assert_called_once()
    assert warning.call_args.args[0] == "Folder not writable"
    assert raw.replace("\x00", "\\0") in warning.call_args.args[1]
    assert dialog._config == {} and dialog._chosen_path is None
    dialog._probe_writable.assert_not_called()
