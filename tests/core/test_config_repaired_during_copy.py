"""Keep a corrected primary published while the damaged bytes are copied."""

import json
from pathlib import Path

from core import config


def test_manual_repair_after_quarantine_copy_survives(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    primary = Path(config.config_path())
    primary.parent.mkdir(parents=True, exist_ok=True)
    primary.write_text("{", encoding="utf-8")
    primary.with_suffix(".json.bak").write_text('{"hotwords":"older"}', encoding="utf-8")
    corrected = {"hotwords": "corrected in editor", "batch_size": 3}
    edit = primary.with_name("edited.json")
    edit.write_text(json.dumps(corrected), encoding="utf-8")
    real_copy = config._copy_legacy_settings

    def copy_then_correct(src, dest, **kwargs):
        real_copy(src, dest, **kwargs)
        if Path(dest) == primary.with_suffix(".json.corrupt"):
            edit.replace(primary)

    monkeypatch.setattr(config, "_copy_legacy_settings", copy_then_correct)
    config.load_config(fetch_online=False)

    assert not edit.exists()
    assert json.loads(primary.read_text(encoding="utf-8")) == corrected


def test_editor_recreates_missing_primary_during_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    primary = Path(config.config_path())
    primary.parent.mkdir(parents=True, exist_ok=True)
    primary.with_suffix(".json.bak").write_text('{"hotwords":"older"}', encoding="utf-8")
    primary.with_suffix(".json.corrupt").write_text("{", encoding="utf-8")
    sync = config.os.fsync

    def recreate(fd):
        sync(fd)
        primary.write_text('{"hotwords":"new"}', encoding="utf-8")

    monkeypatch.setattr(config.os, "fsync", recreate)
    with config._SAVE_LOCK:
        config._recover_locked(str(primary))
    assert json.loads(primary.read_text(encoding="utf-8")) == {"hotwords": "new"}
