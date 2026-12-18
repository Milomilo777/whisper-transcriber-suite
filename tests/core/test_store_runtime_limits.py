"""Distribution policy at config, queue, consent and engine boundaries."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import backends, config, distribution, hardware, history, hub, optional_deps, problem_report, stats, storage
from core.backends import availability


@pytest.fixture
def store(monkeypatch, tmp_path):
    root = tmp_path / "LocalState"
    monkeypatch.setenv("WTS_PROFILE_DIR", str(root))
    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    return root


def test_store_default_consent_and_saved_revocation(store):
    path = Path(config.config_path())
    cfg = config.load_config(fetch_online=False)
    assert cfg["telemetry_opt_in"] is False
    assert not stats.automatic_stats_allowed({})
    assert not stats._saved_consent_allows(path)
    cfg["telemetry_opt_in"] = True
    config.save_config(cfg)
    reloaded = config.load_config(fetch_online=False)
    assert reloaded["telemetry_opt_in"] is True
    assert stats._saved_consent_allows(path)
    reloaded["telemetry_opt_in"] = False
    config.save_config(reloaded)
    assert config.load_config(fetch_online=False)["telemetry_opt_in"] is False
    assert not stats._saved_consent_allows(path)


def test_store_no_error_report_before_consent(store, monkeypatch):
    send = Mock(side_effect=AssertionError("must not send a report"))
    monkeypatch.setattr(problem_report, "urlopen_https_only", send)
    with pytest.raises(problem_report.ProblemReportError, match="statistics"):
        problem_report.send({"stats_url": "https://example.invalid"}, "A problem")
    send.assert_not_called()


def test_store_overrides_stale_disk_settings_and_never_fetches_online_config(store, monkeypatch):
    path = Path(config.config_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"transcribe_backend": "cloud_stt", "device": "cuda",
                                "diarization_enabled": True, "ai_enabled": True,
                                "storage_folder": str(store.parent / "old"),
                                "model_path": str(store.parent / "legacy"),
                                "config_url": "https://example.invalid"}), encoding="utf-8")
    fetch = Mock(side_effect=AssertionError("Store must use the bundled catalog"))
    monkeypatch.setattr(config, "fetch_online_config", fetch)
    cfg = config.load_config()
    assert cfg["transcribe_backend"] == "faster_whisper"
    assert cfg["device"] == "cpu"
    assert cfg["whisper_model"] == "tiny"
    assert not cfg["diarization_enabled"] and not cfg["ai_enabled"]
    assert not cfg["config_url"]
    assert storage.selected_root() is None
    assert history.default_db_path() == store / "data" / "history.db"
    assert hub.default_hub_folder() == store / "cache" / "models"
    assert Path(cfg["model_path"]).is_relative_to(hub.default_hub_folder())
    fetch.assert_not_called()


def test_store_project_and_worker_cannot_reenable_code(store, monkeypatch):
    from core import transcriber

    cfg = config.load_config(fetch_online=False)
    monkeypatch.setattr(transcriber, "config", cfg)
    monkeypatch.setattr(transcriber, "load_config", lambda: dict(cfg))
    task = SimpleNamespace(task_settings={"ai_enabled": True, "demucs_enabled": True},
                           server_overrides={"alignment": "whisperx", "diarization_enabled": True,
                                             "word_timestamps": True})
    with transcriber._runtime_overrides_scope(task):
        assert cfg["model_path"]
        assert cfg["word_timestamps"] is True
        assert cfg["alignment"] == "none"
        assert not cfg["diarization_enabled"]
        assert not cfg["ai_enabled"]
        assert not cfg["demucs_enabled"]


def test_store_runtime_cannot_select_unbundled_engines_or_extras(store, monkeypatch):
    assert [value for _, value in availability.engine_choices(True)] == ["faster_whisper"]
    assert hardware.detect_device_for({"device": "cuda"}) == ("cpu", "int8")
    with pytest.raises(distribution.StoreFeatureUnavailable):
        backends.get_backend("google_cloud_stt")
    assert not optional_deps.can_install()
    monkeypatch.setattr(optional_deps, "extras_dir", lambda: str(store))
    store.mkdir(exist_ok=True)
    monkeypatch.setattr(sys, "path", list(sys.path))
    optional_deps.activate()
    assert str(store) not in sys.path


def test_direct_defaults_and_choices_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(distribution, "is_store_build", lambda: False)
    assert config.load_config(fetch_online=False)["telemetry_opt_in"] is True
    assert stats.automatic_stats_allowed({})
    assert stats._saved_consent_allows(Path(config.config_path()))
    assert "google_cloud_stt" in dict(availability.engine_choices(False)).values()
    assert hardware.detect_device_for({"device": "cuda"})[0] == "cuda"


def test_store_first_launch_seeds_tiny_once_and_keeps_later_model_choice(store, tmp_path, monkeypatch):
    import runpy
    from core import model_manager

    resources = tmp_path / "package"
    source = resources / "store-tiny"
    source.mkdir(parents=True)
    for name in ("model.bin", "config.json", "vocabulary.txt", "tokenizer.json"):
        (source / name).write_bytes(b"tiny fixture")
    monkeypatch.setattr(sys, "_MEIPASS", str(resources), raising=False)
    monkeypatch.setattr(distribution, "bootstrap", lambda: store)
    hook = Path(__file__).resolve().parents[2] / "platform/windows/store/runtime_hook.py"
    runpy.run_path(str(hook))
    cfg = config.load_config(fetch_online=False)
    assert cfg["whisper_model"] == "tiny"
    assert cfg["model"] == model_manager.resolve_model_entry("tiny")
    target = Path(cfg["model_path"])
    assert target == hub.model_folder_for(hub.default_hub_folder(), "faster-whisper-tiny")
    assert sorted(p.name for p in target.iterdir()) == sorted(p.name for p in source.iterdir())
    monkeypatch.setattr(model_manager.offline, "require_online", Mock(side_effect=AssertionError("download")))
    assert model_manager.ensure_model(cfg) == str(target)
    (target / "model.bin").write_bytes(b"keep existing")
    cfg.update(whisper_model="small", model=model_manager.resolve_model_entry("small"), model_path="")
    config.save_config(cfg)
    runpy.run_path(str(hook))
    assert (target / "model.bin").read_bytes() == b"keep existing"
    assert config.load_config(fetch_online=False)["whisper_model"] == "small"


def test_store_failed_seed_does_not_publish_half_a_model(store, tmp_path, monkeypatch):
    from core import store_seed

    source = tmp_path / "store-tiny"
    source.mkdir()
    (source / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    with pytest.raises(FileNotFoundError):
        store_seed.install(store)
    assert list(hub.default_hub_folder().iterdir()) == []
