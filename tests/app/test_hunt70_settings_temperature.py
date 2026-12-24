"""An unreadable GPU temperature is not saved as another number."""
import json
from pathlib import Path
from tkinter import messagebox
from unittest.mock import Mock

import pytest

from app.dialogs import advanced
from core import config
from tests.core.test_advanced_simplified import _V, _fake_app, _fake_dialog


@pytest.mark.parametrize("typed, saved", [
    ("80,5", 80), ("65°", 65), ("۶۵ °C", 65), (" ٨٨ ", 88),
    ("abc", None), ("", None), ("-5", None), ("650", 90), ("1,000", None),
])
def test_typed_temperature(tmp_path, monkeypatch, typed, saved):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    warned = Mock()
    monkeypatch.setattr(messagebox, "showwarning", warned)
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"gpu_temperature_limit_c": 62}), encoding="utf-8")
    box, show = Mock(), Mock()
    value = _V(typed)
    dialog = _fake_dialog(_fake_app(config.load_config(fetch_online=False)),
                          _gpu_temperature_c=value, _gpu_temperature_box=box, _show=show)
    advanced.AdvancedDialog._save_and_close(dialog)
    kept = json.loads(path.read_text(encoding="utf-8"))["gpu_temperature_limit_c"]
    if saved is None:
        assert kept == 62 and value.get() == "62"
        warned.assert_called_once()
        box.focus_set.assert_called_once()
    else:
        assert kept == saved
        warned.assert_not_called()
