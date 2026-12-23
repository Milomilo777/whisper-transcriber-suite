"""Closing the window that opened the AI install window must not stop the install."""
from __future__ import annotations

import threading
import time
import tkinter as tk

import pytest

from app.dialogs import ai_install
from core import llama_runtime, llm, offline
from tests.timing import HANG_TIMEOUT

PLAN = llm.LocalAIPlan(llama_runtime.ASSETS[("windows", "x86_64")], llm.LOCAL_MODELS[0], False)


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    r.withdraw()
    yield r
    r.destroy()


def test_install_finishes_and_switches_ai_on_after_its_opener_closes(root, monkeypatch):
    saved: dict = {}
    release = threading.Event()
    ready: list[bool] = []
    monkeypatch.setattr(ai_install, "update_config", lambda fn: fn(saved))
    monkeypatch.setattr(offline, "is_offline", lambda *a: False)
    monkeypatch.setattr(llm, "local_ai_plan", lambda: PLAN)
    monkeypatch.setattr(llm, "install_local_ai", lambda *a, **k: release.wait(HANG_TIMEOUT))
    root.app_config = {"ai_enabled": False}
    viewer = tk.Toplevel(root)
    dialog = ai_install.AIInstallDialog(viewer, root, on_ready=lambda: ready.append(True))
    dialog._start()

    viewer.destroy()
    assert dialog.winfo_exists(), "the running download lost its window and its Cancel button"
    release.set()
    deadline = time.monotonic() + HANG_TIMEOUT
    while not ready:
        assert time.monotonic() < deadline, "the install was never finished"
        root.update()
        time.sleep(0.01)
    assert saved["ai_enabled"] is True and root.app_config["ai_enabled"] is True
