"""Pre-rebrand (WhisperProject) profile migration for non-installer runs."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import core.config as cfg
from core.history import HistoryDB


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    new = {k: tmp_path / "new" / k for k in ("config", "data", "cache")}
    old = {k: tmp_path / "old" / k for k in ("config", "data", "cache")}
    for p in old.values():
        p.mkdir(parents=True)
    new["config"].mkdir(parents=True)
    monkeypatch.setattr(cfg, "user_config_dir", lambda: new["config"])
    monkeypatch.setattr(cfg, "user_data_dir", lambda: new["data"])
    monkeypatch.setattr(cfg, "user_cache_dir", lambda: new["cache"])
    monkeypatch.setattr(cfg, "config_path", lambda: str(new["config"] / "config.json"))
    monkeypatch.setattr(cfg, "_legacy_config_path", lambda: str(tmp_path / "none.json"))
    monkeypatch.setattr(cfg, "_legacy_app_dirs", lambda: old)
    monkeypatch.setattr(cfg, "_legacy_migration_done", False)
    return new, old


def _model(hub: Path, name: str = "models--Systran--faster-whisper-large-v3") -> None:
    (hub / name).mkdir(parents=True)
    (hub / name / "model.bin").write_bytes(b"x")


def test_fresh_profile_copies_settings_and_reuses_old_hub(dirs):
    new, old = dirs
    (old["config"] / "config.json").write_text(json.dumps({"theme": "dark"}), "utf-8")
    # A real SQLite database verifies semantic preservation; arbitrary "db"
    # bytes must not be accepted as a successfully migrated history.
    with HistoryDB(old["data"] / "history.db") as database:
        database.insert_transcription("legacy.wav")
    _model(old["cache"] / "models")
    (old["cache"] / "llm").mkdir()
    (old["cache"] / "llm" / "m.gguf").write_bytes(b"g")

    config = cfg.load_config(fetch_online=False)

    assert config["theme"] == "dark"
    with sqlite3.connect(new["data"] / "history.db") as connection:
        assert connection.execute("SELECT file_path FROM transcriptions").fetchall() == [("legacy.wav",)]
    assert config["hub_folder"] == str(old["cache"] / "models")
    assert (new["cache"] / "llm" / "m.gguf").is_file()
    assert not (old["cache"] / "llm").exists()
    # Copies, never deletes, the old settings.
    assert (old["config"] / "config.json").is_file()
    assert (old["data"] / "history.db").is_file()


def test_existing_empty_profile_is_rescued_without_overwriting(dirs):
    new, old = dirs
    new_hub = new["cache"] / "models"
    (new["config"] / "config.json").write_text(
        json.dumps({"theme": "light", "hub_folder": str(new_hub)}), "utf-8"
    )
    (old["config"] / "config.json").write_text(json.dumps({"theme": "dark"}), "utf-8")
    _model(old["cache"] / "models")

    config = cfg.load_config(fetch_online=False)

    assert config["theme"] == "light"
    assert config["hub_folder"] == str(old["cache"] / "models")


def test_new_hub_with_models_or_custom_hub_is_left_alone(dirs, tmp_path):
    new, old = dirs
    _model(old["cache"] / "models")
    _model(new["cache"] / "models")
    config = cfg.load_config(fetch_online=False)
    assert str(config.get("hub_folder") or "") in ("", str(new["cache"] / "models"))

    cfg._legacy_migration_done = False
    custom = tmp_path / "custom_hub"
    (new["config"] / "config.json").write_text(
        json.dumps({"hub_folder": str(custom)}), "utf-8"
    )
    assert cfg.load_config(fetch_online=False)["hub_folder"] == str(custom)


def test_existing_new_cache_folder_is_not_replaced(dirs):
    new, old = dirs
    (old["config"] / "config.json").write_text("{}", "utf-8")
    (old["cache"] / "whisper_cpp").mkdir()
    (new["cache"] / "whisper_cpp").mkdir(parents=True)
    cfg.load_config(fetch_online=False)
    assert (old["cache"] / "whisper_cpp").is_dir()


def test_no_legacy_profile_is_a_noop(dirs, monkeypatch):
    new, _old = dirs
    monkeypatch.setattr(cfg, "_legacy_app_dirs", lambda: None)
    cfg.load_config(fetch_online=False)
    assert not (new["config"] / "config.json").exists()


def test_pre_rebrand_voices_and_progress(dirs, monkeypatch):
    from core import _checkpoint as cp, voiceprint
    from contextlib import closing

    new, old = dirs
    with closing(voiceprint._open_db(old["data"] / "voices.db")) as db:
        voiceprint.enrol_with_vector("می‌روم", [0.5, 0.25], conn=db)
    media = str(Path("tests/fixtures/sample.wav").resolve())
    monkeypatch.setattr(cp, "user_data_dir", lambda: old["data"])
    cp.write_checkpoint(media, backend="tiny", model_name="tiny", language="fa",
                        language_probability=1, cfg_fingerprint="x", last_end_time=1,
                        segments=[{"text": "中文", "start": 0, "end": 1}], checkpoint_time=1)
    original = cp.checkpoint_path(media)
    data = original.read_bytes()
    original.with_name("a" * 40 + ".json").write_bytes(data)
    monkeypatch.setattr(cp, "user_data_dir", lambda: new["data"])
    cfg.migrate_legacy_app_data()
    target = cp.checkpoint_path(media)
    assert target.read_bytes() == original.read_bytes() == data
    assert not target.with_name("a" * 40 + ".json").exists()
    with closing(voiceprint._open_db(new["data"] / "voices.db")) as db:
        assert voiceprint.list_voices(conn=db)[0].name == "می‌روم"
    target.unlink()
    monkeypatch.setattr(cfg, "_legacy_migration_done", False)
    cfg.migrate_legacy_app_data()
    assert not target.exists()


def test_offline_checkpoint(dirs, monkeypatch, tmp_path):
    from core import _checkpoint as cp

    new, old = dirs
    media = [tmp_path / name for name in ("می‌روم.wav", "中文.wav", "other.wav")]
    monkeypatch.setattr(cp, "user_data_dir", lambda: old["data"])
    for path in media:
        path.write_bytes(Path("tests/fixtures/sample.wav").read_bytes())
        cp.write_checkpoint(str(path), backend="tiny", model_name="tiny", language="fa",
                            language_probability=1, cfg_fingerprint="x", last_end_time=1,
                            segments=[{"text": "中文", "start": 0, "end": 1}], checkpoint_time=1)
    saved = cp.checkpoint_path(str(media[0])).read_bytes()
    offline = media[0].rename(tmp_path / "offline")
    media[2].write_bytes(b"replacement")
    monkeypatch.setattr(cp, "user_data_dir", lambda: new["data"])
    pending, ready, replaced = [cp.checkpoint_path(str(path)) for path in media]
    cfg.migrate_legacy_app_data()
    assert not pending.exists() and not replaced.exists()
    ready.unlink()
    offline.rename(media[0])
    cfg._legacy_migration_done = False
    cfg.migrate_legacy_app_data()
    assert not ready.exists() and not replaced.exists()
    assert pending.read_bytes() == saved


def test_invalid_pending_receipt(dirs):
    new, old = dirs
    source = old["data"] / "partials"
    source.mkdir()
    (source / "bad.json").write_text("{}", "utf8")
    marker, intent = cfg._legacy_database_intent(old, new["config"] / "config.json", "partials")
    raw = json.dumps({**intent, "pending": 1})
    marker.write_text(raw, "utf8")
    cfg.migrate_legacy_app_data()
    assert marker.read_text("utf8") == raw


def test_checkpoint_read_retry(dirs, monkeypatch, tmp_path):
    from core import _checkpoint as cp

    new, old = dirs
    monkeypatch.setattr(cp, "user_data_dir", lambda: old["data"])
    paths = []
    for name in ("می‌روم.wav", "中文.wav"):
        media = tmp_path / name
        media.write_bytes(Path("tests/fixtures/sample.wav").read_bytes())
        cp.write_checkpoint(str(media), backend="tiny", model_name="tiny", language="fa",
                            language_probability=1, cfg_fingerprint="x", last_end_time=1,
                            segments=[{"text": "中文", "start": 0, "end": 1}], checkpoint_time=1)
        paths.append(cp.checkpoint_path(str(media)))
    first, second = (new["data"] / "partials" / p.name for p in paths)
    read, glob = Path.read_bytes, Path.glob

    def locked(path):
        if path == paths[1]:
            raise PermissionError("locked")
        return read(path)

    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", locked)
        m.setattr(Path, "glob", lambda p, pat: iter(paths) if p == paths[0].parent else glob(p, pat))
        cfg.migrate_legacy_app_data()
    first.unlink()
    cfg._legacy_migration_done = False
    cfg.migrate_legacy_app_data()
    assert not first.exists()
    assert second.read_bytes() == paths[1].read_bytes()
