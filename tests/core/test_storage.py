"""Storage choices are profile-local and take effect only on publication."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import config, storage


@pytest.fixture
def profile(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(path))
    monkeypatch.setattr(config, "user_cache_dir", lambda: tmp_path / "cache")
    path.write_text("{}", encoding="utf-8")
    return path


def test_old_profile_keeps_default_cache_and_system_temp(profile, tmp_path):
    assert storage.cache_root(tmp_path) == tmp_path
    assert storage.temp_dir() is None
    merged = config.merge_config_sources(config.DEFAULT_CONFIG, {"storage_folder": str(tmp_path)}, {})
    assert not merged["storage_folder"]


def test_only_a_saved_absolute_choice_redirects_large_files(profile, tmp_path):
    profile.write_text('{"storage_folder":"relative"}', encoding="utf-8")
    assert storage.selected_root() is None
    root = storage.new_folder(tmp_path)
    assert root.parent == tmp_path and not root.exists()
    storage.reserve(root)
    assert storage.selected_root() is None
    profile.write_text(json.dumps({"storage_folder": str(root)}), encoding="utf-8")
    assert storage.cache_root(tmp_path) == root
    assert storage.temp_dir() == str(root / "temp")
    assert (root / "temp").is_dir()
    assert config.user_cache_dir() == tmp_path / "cache"


def test_destination_is_never_reused_or_recreated_after_disconnect(tmp_path):
    root = storage.new_folder(tmp_path)
    root.mkdir()
    (root / "pylibs").mkdir()
    with pytest.raises(FileExistsError):
        storage.reserve(root)
    with pytest.raises(FileNotFoundError):
        storage.reserve(storage.new_folder(tmp_path / "gone"))


def test_transient_read_error_keeps_only_this_profiles_last_choice(profile, tmp_path, monkeypatch):
    root = storage.new_folder(tmp_path)
    profile.write_text(json.dumps({"storage_folder": str(root)}), encoding="utf-8")
    assert storage.selected_root() == root
    monkeypatch.setattr(config, "_read_config_file", lambda *a, **kw: ("unreadable", None))
    assert storage.selected_root() == root
    monkeypatch.setattr(config, "config_path", lambda: str(tmp_path / "different.json"))
    with pytest.raises(OSError):
        storage.selected_root()


def test_new_worker_never_guesses_a_drive_when_settings_are_unreadable(profile, monkeypatch):
    from core import optional_deps

    monkeypatch.setattr(config, "_read_config_file", lambda *a, **kw: ("unreadable", None))
    for resolve in (optional_deps.extras_dir, storage.temp_dir):
        with pytest.raises(OSError, match="config.json"):
            resolve()


def test_disconnected_managed_hub_never_silently_downloads_to_default(profile, tmp_path, monkeypatch):
    root = tmp_path / "removed"
    hub = root / "models"
    monkeypatch.setattr(config, "_drive_is_mounted", lambda path: False)
    cfg = {"storage_folder": str(root), "hub_folder": str(hub), "model": {"name": "tiny"}}
    loaded = config._apply_runtime_fallbacks(cfg)
    assert loaded["hub_folder"] == str(hub)
    assert Path(loaded["model_path"]).parent == hub
    assert not root.exists()
    legacy = config._apply_runtime_fallbacks({"hub_folder": str(hub)})
    assert legacy["hub_folder"] == str(config.user_cache_dir() / "models")


@pytest.fixture
def assets(profile, tmp_path):
    cache = config.user_cache_dir()
    model = cache / "models" / "models--vendor--tiny" / "model.bin"
    extra = cache / "pylibs" / "pkg" / "weights"
    for item in (model, extra):
        item.parent.mkdir(parents=True)
        item.write_bytes(b"model data")
    return model, extra, storage.new_folder(tmp_path)


def test_verified_move_updates_only_managed_locations(profile, assets):
    model, extra, root = assets
    other = model.parent.parent / "notes.txt"
    other.write_text("keep", encoding="utf-8")
    settings = {"theme": "light", "model_path": str(model.parent),
                "language_model_previous": {"model_path": str(model.parent)}}
    profile.write_text(json.dumps(settings), encoding="utf-8")

    def ready():
        assert model.is_file() and extra.is_file()
        assert (root / "pylibs" / "pkg" / "weights").read_bytes() == extra.read_bytes()
        assert storage.selected_root() is None
        config.update_config(lambda current: current.update(theme="dark"))
        return True

    result = storage.move_files(settings, root, ready)
    saved = json.loads(profile.read_text(encoding="utf-8"))
    target = root / "models" / model.parent.name
    assert saved["storage_folder"] == str(root) and saved["theme"] == "dark"
    assert saved["hub_folder"] == str(root / "models")
    assert saved["language_model_previous"]["model_path"] == str(target)
    assert result.changes["model_path"] == str(target)
    assert (target / "model.bin").read_bytes() == b"model data"
    assert other.exists() and not extra.exists() and not model.exists()


@pytest.mark.parametrize("phase", ["copy", "verify", "busy", "save", "stale", "changed"])
def test_interrupted_move_keeps_originals(profile, assets, monkeypatch, phase):
    model, extra, root = assets

    def fail(*args):
        raise OSError("interrupted")

    if phase == "copy":
        monkeypatch.setattr(storage, "_copy_file", fail)
    if phase == "verify":
        monkeypatch.setattr(storage, "_digest", lambda path: b"wrong")
    if phase == "save":
        monkeypatch.setattr(config, "update_config", fail)

    def ready():
        if phase == "stale":
            config.update_config(lambda current: current.update(hub_folder="elsewhere"))
        if phase == "changed":
            extra.write_bytes(b"new version")
        return phase != "busy"

    with pytest.raises(OSError):
        storage.move_files({}, root, ready)
    assert storage.selected_root() is None
    assert extra.is_file() and model.read_bytes() == b"model data"


def test_cleanup_keeps_changed_and_external_originals(profile, assets, tmp_path, monkeypatch):
    model, extra, root = assets
    custom = tmp_path / "shared"
    model.parent.parent.rename(custom)
    settings = {"hub_folder": str(custom)}
    profile.write_text(json.dumps(settings), encoding="utf-8")
    real = config.update_config

    def after_switch(fn):
        saved = real(fn)
        extra.write_bytes(b"late install")
        return saved

    monkeypatch.setattr(config, "update_config", after_switch)
    result = storage.move_files(settings, root, lambda: True)
    assert result.kept and storage.selected_root() == root
    assert extra.read_bytes() == b"late install"
    assert (custom / model.parent.name / model.name).exists()
    assert (root / "models" / model.parent.name / model.name).exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_cpp_model_follows_hub_from_either_layout(profile, assets, legacy):
    _, _, root = assets
    cache = config.user_cache_dir()
    folder = (cache if legacy else cache / "models") / "whisper_cpp"
    folder.mkdir()
    (folder / "weights.bin").write_bytes(b"weights")
    storage.move_files({}, root, lambda: True)
    assert (root / "models" / "whisper_cpp" / "weights.bin").read_bytes() == b"weights"


def test_move_rejects_nested_destination_before_copy(profile, assets):
    model, _, _ = assets
    nested = storage.new_folder(model.parent)
    with pytest.raises(OSError):
        storage.move_files({}, nested, lambda: True)
    assert not nested.exists() and model.exists()


def test_window_starting_during_publication_retains_old_files(profile, assets):
    from core.history import HistoryDB

    model, extra, root = assets
    peer = None

    def ready():
        nonlocal peer
        # A launcher has started reading the old settings but has not yet
        # opened History. Its slot remains held until its process exits.
        peer = HistoryDB._lock_slot(profile.with_name(".storage-reader-1"))
        return True

    with storage.profile_reader():
        try:
            result = storage.move_files({}, root, ready)
            assert result.kept and storage.selected_root() == root
            assert model.is_file() and extra.is_file()
        finally:
            if peer is not None:
                peer.close()
    assert not storage._another_reader(profile.parent)


def test_no_link_traversal_during_move_or_scratch_sweep(profile, assets, tmp_path):
    model, _, root = assets
    try:
        (model.parent / "outside").symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("creating links is not available")
    with pytest.raises(OSError):
        storage.move_files({}, root, lambda: True)
    profile.write_text(json.dumps({"storage_folder": str(tmp_path)}), encoding="utf-8")
    (tmp_path / "temp").symlink_to(model.parent, target_is_directory=True)
    with pytest.raises(OSError):
        storage.temp_dir()
    assert model.exists()
