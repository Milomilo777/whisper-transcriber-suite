"""The Live language check must cover the model the worker actually loads."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import live_service
from app.widgets import live_tab
from core import hardware, live_model, model_manager
from tests.timing import HANG_TIMEOUT


def test_picker_matches_resolved_worker_but_not_an_override(tmp_path):
    from core.config import _apply_runtime_fallbacks

    ui = live_model.live_model_config({"hub_folder": str(tmp_path)}, "tiny")
    assert ui
    ui["model_path"] = ""
    worker = _apply_runtime_fallbacks(dict(ui))
    assert live_model.main_model_identity(ui) == live_model.main_model_identity(worker)
    worker["model_path"] = str(tmp_path / "other")
    assert live_model.main_model_identity(ui) != live_model.main_model_identity(worker)


def test_same_live_slug_at_a_different_hub_is_rejected(monkeypatch, tmp_path):
    first = live_model.live_model_config({"hub_folder": str(tmp_path / "first")}, "tiny")
    assert first
    monkeypatch.setenv(live_model.LIVE_MODEL_ENV, "tiny")
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(first))
    monkeypatch.setattr(live_model, "is_downloaded", lambda cfg: True)
    with pytest.raises(RuntimeError, match="settings changed"):
        live_model.prepare_worker_model({"hub_folder": str(tmp_path / "second")})


def test_main_persian_model_rejects_english_and_french():
    cfg = dict(transcribe_backend="nvidia_asr", live_model="main", whisper_model="tiny",
               nvidia_asr_model_id="mehdi-hf/nemotron-asr-streaming-farsi")
    app = SimpleNamespace(app_config=cfg)
    for lang in ("en", "fr"):
        with pytest.raises(RuntimeError, match="fa"):
            live_tab._prepare_live_model(app, lang)
    assert live_tab._prepare_live_model(app, "fa") is None
    assert live_model.live_alternative(dict(cfg, transcribe_backend="cloud_stt"),
                                       "fr", "cuda", "tiny.en") == ("tiny", "tiny")


@pytest.mark.parametrize("change", ["weights_moved", "second_window", "unchanged"])
def test_french_start_cannot_silently_load_english_only(tmp_path, monkeypatch, change):
    from core import transcriber

    base = dict(hub_folder=str(tmp_path), transcribe_backend="faster_whisper")
    tiny = live_model.live_model_config(base, "tiny")
    english = live_model.live_model_config(base, "tiny.en")
    assert tiny and english
    for config in (tiny, english):
        folder = Path(config["model_path"])
        folder.mkdir()
        (folder / "model.bin").write_bytes(b"installed marker")
    before = english.copy() if change == "weights_moved" else tiny.copy()
    before["live_model"] = "tiny" if change == "weights_moved" else "main"
    app = SimpleNamespace(
        app_config=before, live_lang_var=SimpleNamespace(get=lambda: "French"),
        post_to_main=lambda fn: fn(), log=Mock(),
    )
    monkeypatch.setattr(hardware, "detect_device_for", lambda cfg: ("cpu", "int8"))
    ready = []
    live_tab._check_model_language(app, lambda: ready.append(True))
    assert ready == [True] and live_tab._selected_language_code(app) == "fr"
    slug = live_tab._prepare_live_model(app, "fr")
    assert live_model.effective_live_slug(before, "fr", "cpu") == "tiny"
    if change == "weights_moved":
        Path(tiny["model_path"]).rename(tmp_path / "moved")

    # Capture the actual worker environment without launching a child.
    launch = Mock(return_value=SimpleNamespace(stdout=None))
    monkeypatch.setattr(hardware, "transcription_worker_env", lambda: {})
    monkeypatch.setattr(live_service.subprocess, "Popen", launch)
    worker = live_service.LiveTranscriber(
        "gui.py", language="fr", model_slug=slug,
        expected_main=live_model.main_model_identity(before),
    )
    worker.start(wait_ready=False)
    worker._reader.join(timeout=HANG_TIMEOUT)
    env = launch.call_args.kwargs["env"]
    for key in (live_model.LIVE_MODEL_ENV, live_model.LIVE_MAIN_ENV):
        if key in env:
            monkeypatch.setenv(key, env[key])
        else:
            monkeypatch.delenv(key, raising=False)

    # The worker reads the saved main model afresh on import.
    disk = dict(tiny if change == "unchanged" else english, live_model=before["live_model"])
    monkeypatch.setattr(transcriber, "config", disk)
    monkeypatch.setattr(transcriber, "MODEL", None)
    monkeypatch.setattr(transcriber, "MODEL_READY", False)
    monkeypatch.setattr(transcriber, "PIPELINE", None)
    load = Mock(return_value=object())
    monkeypatch.setattr(transcriber, "_load_selected_whisper_model", load)
    monkeypatch.setattr(transcriber, "_wrap_for_batched", lambda model: None)
    assert model_manager.english_only_mismatch(disk, "tiny.en", "fr")
    if change != "unchanged":
        with pytest.raises(RuntimeError, match="Live model"):
            live_model.prepare_worker_model(disk)
        load.assert_not_called()
        return
    live_model.prepare_worker_model(disk)
    assert transcriber.load_existing_model()
    assert load.call_args.args[0] == tiny["model_path"]


@pytest.mark.parametrize(("engine", "key"), [
    ("nvidia_asr", "nvidia_asr_model_id"), ("mlx_whisper", "hub_folder"),
])
def test_live_detects_alternate_model_change(monkeypatch, engine, key):
    config = {"transcribe_backend": engine, key: "first"}
    monkeypatch.delenv(live_model.LIVE_MODEL_ENV, raising=False)
    monkeypatch.setenv(live_model.LIVE_MAIN_ENV, live_model.main_model_identity(config))
    assert live_model.prepare_worker_model(config) is None
    config[key] = "second"
    with pytest.raises(RuntimeError, match="Live model"):
        live_model.prepare_worker_model(config)


def test_live_probe_only_sends_device_choices_to_the_child(monkeypatch):
    from core import hardware_probe

    query = Mock(return_value={"device": "cuda"})
    monkeypatch.setattr(hardware_probe, "query", query)
    monkeypatch.setattr(hardware, "detect_device_for", lambda cfg: pytest.fail("native desktop probe"))
    assert live_tab._live_device({"device": "auto", "compute_type": "int8", "other": 1}) == "cuda"
    query.assert_called_once_with("device", request={"device": "auto", "compute_type": "int8"})


def test_live_device_change_cannot_bypass_language_check(monkeypatch):
    app = SimpleNamespace(app_config={"live_model": "auto", "whisper_model": "tiny.en"})
    assert live_tab._english_only_slug(app, "fr", "cpu") is None
    monkeypatch.setattr(live_tab, "_live_device", lambda config: "cuda")
    with pytest.raises(RuntimeError, match="Live model"):
        live_tab._prepare_live_model(app, "fr")
    app._live_en_only_kept = {("tiny.en", "fr")}
    assert live_tab._prepare_live_model(app, "fr") is None
