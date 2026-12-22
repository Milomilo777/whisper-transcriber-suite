"""The install window for the offline AI, and how Advanced and the viewer reach it."""
from __future__ import annotations

import threading
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from app.dialogs import ai_install
from app.dialogs import transcript_viewer as tv
from core import config, llama_runtime, llm, offline
from core.verified_download import DownloadCancelled
from tests.timing import HANG_TIMEOUT

ASSET = llama_runtime.ASSETS[("windows", "x86_64")]
PLAN = llm.LocalAIPlan(ASSET, llm.LOCAL_MODELS[0], False)


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def saved(monkeypatch):
    """The changes written to config.json."""
    changes: dict = {}
    monkeypatch.setattr(ai_install, "update_config", lambda fn: fn(changes))
    monkeypatch.setattr(offline, "is_offline", lambda *a: False)
    return changes


def _open(root, monkeypatch, plan=PLAN, **kwargs):
    if isinstance(plan, BaseException):
        def local_ai_plan():
            raise plan
        monkeypatch.setattr(llm, "local_ai_plan", local_ai_plan)
    else:
        monkeypatch.setattr(llm, "local_ai_plan", lambda: plan)
    app = SimpleNamespace(app_config={"ai_enabled": False, "llm_provider": "remote"})
    return ai_install.AIInstallDialog(root, app, **kwargs), app


def _pump(dialog, done) -> None:
    deadline = time.monotonic() + HANG_TIMEOUT
    while not done():
        assert time.monotonic() < deadline, "the window did not finish"
        dialog.update()
        time.sleep(0.01)


def _texts(widget) -> list[str]:
    found = []
    for child in widget.winfo_children():
        if child.winfo_class() in ("TLabel", "TButton"):
            found.append(str(child.cget("text")))
        found += _texts(child)
    return found


def test_names_sizes_and_licences_are_shown_before_anything_is_downloaded(root, saved, monkeypatch):
    monkeypatch.setattr(llm, "install_local_ai", lambda *a, **k: pytest.fail("downloaded without consent"))
    dialog, _app = _open(root, monkeypatch)
    dialog.update()
    shown = "\n".join(_texts(dialog))
    for part in ("Qwen3.5 2B", "1.2 GB", "Apache-2.0", "llama.cpp", "18.6 MB", "MIT", "not sent anywhere"):
        assert part in shown
    dialog._close()
    assert not dialog.winfo_exists() and not saved


def test_download_switches_the_local_ai_on(root, saved, monkeypatch):
    ready = []

    def install(plan, *, progress_cb, cancel_event):
        assert plan is PLAN
        progress_cb(plan.size, plan.size)

    monkeypatch.setattr(llm, "install_local_ai", install)
    dialog, app = _open(root, monkeypatch, on_ready=lambda: ready.append(True))
    dialog._start()
    _pump(dialog, lambda: not dialog._running)
    assert saved == {"ai_enabled": True, "llm_provider": "local"}
    assert app.app_config["ai_enabled"] is True and app.app_config["llm_provider"] == "local"
    assert ready == [True] and dialog._status.get() == "The AI tools are ready."
    dialog._close()


def test_cancel_stops_the_download_and_changes_no_setting(root, saved, monkeypatch):
    started = threading.Event()

    def install(plan, *, progress_cb, cancel_event):
        started.set()
        assert cancel_event.wait(HANG_TIMEOUT)
        raise DownloadCancelled("cancelled")

    monkeypatch.setattr(llm, "install_local_ai", install)
    dialog, app = _open(root, monkeypatch)
    dialog._start()
    assert started.wait(HANG_TIMEOUT)
    dialog._close()
    _pump(root, lambda: not dialog.winfo_exists())
    assert not saved and app.app_config["ai_enabled"] is False


def test_work_offline_refuses_with_the_reason_and_can_be_retried(root, saved, monkeypatch):
    monkeypatch.setattr(offline, "is_offline", lambda *a: True)
    monkeypatch.setattr(llm, "install_local_ai", lambda *a, **k: None)
    dialog, _app = _open(root, monkeypatch)
    dialog._start()
    assert "Work offline is on" in dialog._status.get() and not dialog._running
    monkeypatch.setattr(offline, "is_offline", lambda *a: False)
    dialog._start()
    _pump(dialog, lambda: not dialog._running)
    assert saved["ai_enabled"] is True
    dialog._close()


def test_a_failure_shows_the_reason_and_offers_another_try(root, saved, monkeypatch):
    def install(plan, **_kw):
        raise RuntimeError("Not enough free disk space")

    monkeypatch.setattr(llm, "install_local_ai", install)
    dialog, _app = _open(root, monkeypatch)
    dialog._start()
    _pump(dialog, lambda: not dialog._running)
    assert "Not enough free disk space" in dialog._status.get() and not saved
    assert dialog._download_btn.cget("text") == "Try again" and not dialog._download_btn.instate(["disabled"])
    dialog._close()


@pytest.mark.parametrize("error, words", [
    (llm.LocalAIUnsupported("no build for this system"), "macOS 13.3"),
    (llm.LocalAIUnsupported("memory", min_ram_gb=4), "at least 4 GB of memory"),
])
def test_an_unsupported_computer_is_told_so_and_gets_no_download_button(root, saved, monkeypatch, error, words):
    dialog, _app = _open(root, monkeypatch, plan=error)
    dialog.update()
    assert words in dialog._status.get()
    assert not dialog._download_btn.winfo_manager()
    dialog._start()
    assert not dialog._running
    dialog._close()


def test_installed_files_are_only_checked(root, saved, monkeypatch):
    monkeypatch.setattr(offline, "is_offline", lambda *a: True)  # a check needs no network
    calls = []
    monkeypatch.setattr(llm, "install_local_ai", lambda plan, **_kw: calls.append(plan.size))
    dialog, _app = _open(root, monkeypatch, plan=llm.LocalAIPlan(None, llm.LOCAL_MODELS[0], True))
    _pump(dialog, lambda: bool(saved))
    assert calls == [0]
    dialog._close()


def test_a_missing_custom_model_does_not_hide_the_installed_one(saved, tmp_path):
    cfg = {"ai_model_path": str(tmp_path / "gone.gguf")}
    ai_install.enable_local_ai(cfg)
    assert saved["ai_model_path"] == "" and cfg["ai_model_path"] == ""


def test_enabling_updates_the_save_baseline(saved):
    cfg = config.LoadedConfig({"ai_enabled": False, "llm_provider": "remote"})
    cfg._config_baseline = {"ai_enabled": False, "llm_provider": "remote"}
    ai_install.enable_local_ai(cfg)
    assert cfg._config_baseline == {"ai_enabled": True, "llm_provider": "local"}


def test_the_viewer_opens_the_same_window_when_nothing_is_installed(monkeypatch):
    monkeypatch.setattr(llm, "build_runner_from_config", lambda cfg: None)
    opened = []
    monkeypatch.setattr(ai_install, "AIInstallDialog", lambda *a, **k: opened.append(a))
    viewer = SimpleNamespace(
        _llm_runner=None, _llm_runner_cache_key=None, _closing=False, master="app",
        winfo_exists=lambda: True, _post_to_main=lambda fn: fn(),
        _app_config=lambda: {"ai_enabled": True, "llm_provider": "local"})
    runner, reason = tv.TranscriptViewer._get_llm_runner(viewer)
    assert runner is None and "isn't installed" in reason
    assert opened == [(viewer, "app")]


def test_the_viewer_does_not_open_it_for_a_remote_provider(monkeypatch):
    monkeypatch.setattr(ai_install, "AIInstallDialog", lambda *a, **k: pytest.fail("wrong window"))
    viewer = SimpleNamespace(
        _llm_runner=None, _llm_runner_cache_key=None, _closing=False, master="app",
        winfo_exists=lambda: True, _post_to_main=lambda fn: fn(),
        _app_config=lambda: {"ai_enabled": True, "llm_provider": "remote"})
    assert tv.TranscriptViewer._get_llm_runner(viewer)[0] is None
