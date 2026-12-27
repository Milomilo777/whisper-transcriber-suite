import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from core import config


def test_launch_waits_for_choice(monkeypatch):
    pending, seen = [], []
    app = SimpleNamespace(_start_ran=False, _quick_start_open=False, _closing=False,
                          after=lambda delay, callback: pending.append(callback), model="old")
    app.open_paths = lambda paths, **kw: ui.App.open_paths(app, paths, **kw)
    monkeypatch.setattr(ui, "batch_choices", lambda host: seen.append(host.model))
    monkeypatch.setattr(ui.App, "_accept_paths", lambda *args: None)
    app.open_paths(["می‌روم.wav", "中文.wav"])
    assert not seen
    app._start_ran = app._quick_start_open = True
    pending.pop()()
    assert not seen
    app.model, app._quick_start_open = "small", False
    pending.pop()()
    assert seen == ["small"] and not pending
