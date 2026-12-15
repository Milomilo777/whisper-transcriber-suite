"""A later hotwords edit must not undo another window's export settings."""

import json
from pathlib import Path

from app.dialogs import advanced
from core import config
from tests.core.test_advanced_simplified import _V, _fake_app, _fake_dialog


def test_checkboxes_do_not_rewrite_untouched_choices(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"output_formats": ["srt", "json", "txt"]}), encoding="utf-8")
    first = config.load_config(fetch_online=False)
    second = config.load_config(fetch_online=False)
    dialog = _fake_dialog(
        _fake_app(second), _hotwords=_V("terms"),
        _format_vars={name: _V(name in second["output_formats"]) for name in advanced.supported_formats()},
        _alignment_enabled=_V(second.get("alignment", "none") == "stable_ts"),
    )
    first.update(output_formats=["vtt"], alignment="stable_ts")
    config.save_config(first)
    advanced.AdvancedDialog._save_and_close(dialog)

    latest = config.load_config(fetch_online=False)
    assert latest["hotwords"] == "terms"
    assert (latest["output_formats"], latest["alignment"]) == (["vtt"], "stable_ts")
