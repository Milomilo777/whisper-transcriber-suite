"""Files dropped while Quick start is open forget that "Run on" was the paired computer.

Real code: App.open_paths, batch_choices and _lan_destination, compiled out of app/app.py
(a real main window is not needed).
"""
import ast
import os
from types import SimpleNamespace
from typing import NamedTuple

from pathlib import Path

SRC = Path(__file__).resolve().parents[1]

WANTED = {"open_paths", "batch_choices", "_lan_destination", "BatchChoices"}


def load():
    tree = ast.parse((SRC / "app" / "app.py").read_text(encoding="utf-8"))
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in WANTED]
    module = ast.parse("from __future__ import annotations")
    module.body += nodes
    accepted = []
    names = {
        "os": os, "NamedTuple": NamedTuple, "mac_native": SimpleNamespace(DRAIN_POLL_MS=50),
        "_inst_attr": lambda obj, name, default=None: obj.__dict__.get(name, default),
        "_model_selection": lambda app: ("faster_whisper", "turbo"),
        "App": SimpleNamespace(
            _transcribe_translation_warning=lambda app: "", _collect_paths=lambda items, media, **k: items,
            _accept_paths=lambda app, found, empty, choices=None, current=None, batch=False: accepted.append(choices)),
    }
    exec(compile(module, "app.py", "exec"), names)
    return names["open_paths"], accepted


def test_destination_survives_quick_start():
    open_paths, accepted = load()
    later = []
    app = SimpleNamespace(
        _quick_start_open=True, _start_ran=True, _closing=False, after=lambda ms, call: later.append(call),
        _selected_transcribe_language=lambda: None, app_config={}, _pending_pick=None,
        _run_input_check=lambda work, done: done(work()),
        _lan_selected=True, _lan_epoch=3, _lan_name="Office PC", _lan_model="large-v3")
    app.open_paths = lambda items, **options: open_paths(app, items, **options)

    app.open_paths(["a.mp3", "b.mp3"], manual=True)  # what the drop handler calls
    assert not accepted and len(later) == 1
    app._quick_start_open = False
    later.pop()()

    assert accepted[0].lan_destination == (3, "Office PC", "large-v3")


def test_same_drop_without_quick_start_goes_to_the_paired_computer():
    """Control: passes today, so the failure above is the lost argument and nothing else."""
    open_paths, accepted = load()
    app = SimpleNamespace(
        _quick_start_open=False, _start_ran=True, _closing=False, _selected_transcribe_language=lambda: None,
        app_config={}, _pending_pick=None, _run_input_check=lambda work, done: done(work()),
        _lan_selected=True, _lan_epoch=3, _lan_name="Office PC", _lan_model="large-v3")
    open_paths(app, ["a.mp3", "b.mp3"], manual=True)
    assert accepted[0].lan_destination == (3, "Office PC", "large-v3")
