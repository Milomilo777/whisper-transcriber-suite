"""Hub folder validation without a Tk root."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import hub_setup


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
