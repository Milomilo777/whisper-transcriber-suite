"""Exercise the callbacks wired by the main tab builders without a Tk root."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.widgets import tabs
from core.task import TranscriptionTask


class _AppStub:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


class _Variable:
    def __init__(self, *, value="", **_kwargs):
        self.value = value

    def get(self):
        return self.value

    def trace_add(self, *_args):
        pass


@pytest.fixture
def widgets(monkeypatch):
    ttk = SimpleNamespace(**{
        name: Mock() for name in (
            "Frame", "Label", "Treeview", "Progressbar", "Spinbox", "Checkbutton", "Entry",
        )
    })
    ttk.Button = Mock(side_effect=lambda _parent, *, command, **_opts: Mock(invoke=command))
    monkeypatch.setattr(tabs, "ttk", ttk)
    monkeypatch.setattr(tabs, "tk", SimpleNamespace(
        StringVar=_Variable, BooleanVar=_Variable, IntVar=_Variable,
    ))
    for name in ("help_icon", "bind_tooltip", "_AutoScrollbar", "fit_progress_column",
                 "section_labelframe"):
        monkeypatch.setattr(tabs, name, Mock())
    monkeypatch.setattr(tabs.fonts, "font", Mock())
    return ttk


@pytest.mark.parametrize("model_ready", [False, True])
def test_queue_rerun_requests_the_model_once(widgets, model_ready, tmp_path, monkeypatch, run_batch_checks_inline):
    monkeypatch.chdir(tmp_path)
    for name in ("one.wav", "two.wav", "three.wav"):
        (tmp_path / name).touch()
    app = run_batch_checks_inline(_AppStub())
    app.queue = [TranscriptionTask(name) for name in ("one.wav", "two.wav", "three.wav")]
    app.queue[0].status = "finished"
    app.queue[1].status = "error"
    app._selected_tasks = lambda: list(app.queue)
    ready = Mock(return_value=model_ready)
    app.transcription_service = SimpleNamespace(ensure_worker_ready=ready)
    for method in ("_action_bar_apply", "_action_bar_rerun", "_rerun_task", "_bulk_rerun",
                   "_active_dup_in_queue"):
        if hasattr(App, method):
            setattr(app, method, getattr(App, method).__get__(app))

    tabs.build_queue_tab(app, Mock())
    app.queue_action_buttons["rerun"].invoke()
    ready.assert_called_once_with(app)
    assert [task.file_path for task in app.queue] == (  # the failed row made room for its new run
        ["one.wav", "three.wav", "one.wav", "two.wav"] if model_ready else ["one.wav", "two.wav", "three.wav"]
    )
    if model_ready:
        assert app.queue[-1].source_identity is not None


@pytest.fixture
def server_port(widgets, monkeypatch):
    app = _AppStub()
    app.app_config = {"server_port": 8000}
    for method in ("_save_server_prefs", "_save_server_port"):
        if hasattr(App, method):
            setattr(app, method, getattr(App, method).__get__(app))
    saved = []
    monkeypatch.setattr("app.app.save_config", lambda cfg: saved.append(dict(cfg)))
    monkeypatch.setattr(tabs, "Disclosure", Mock())
    tabs.build_server_tab(app, Mock())
    widgets.Spinbox.assert_called_once()
    bindings = dict(call.args for call in widgets.Spinbox.return_value.bind.call_args_list)
    return app, bindings, saved


@pytest.mark.parametrize("event", ["<FocusOut>", "<Return>"])
def test_port_edit_is_saved_from_its_spinbox(server_port, event):
    app, bindings, saved = server_port
    app.server_port_var.value = "9000"
    assert event in bindings
    bindings[event](None)
    assert saved[-1]["server_port"] == 9000


def test_incomplete_port_edit_leaves_the_saved_port_in_place(server_port):
    app, bindings, saved = server_port
    app.server_port_var.value = ""
    if callback := bindings.get("<FocusOut>"):
        callback(None)
    assert app.app_config["server_port"] == 8000
    assert not saved


@pytest.mark.parametrize("edit", ["9000.5", "9_000"])
def test_port_editor_preserves_invalid_text_until_it_is_valid(widgets, monkeypatch, edit):
    from functools import partial
    import tkinter as tk

    interp = tk.Tcl()
    monkeypatch.setattr(tabs.tk, "IntVar", partial(tk.IntVar, interp))
    monkeypatch.setattr(tabs.tk, "StringVar", partial(tk.StringVar, interp))
    monkeypatch.setattr("app.app.save_config", Mock())
    monkeypatch.setattr(tabs, "Disclosure", Mock())
    app = _AppStub()
    app.app_config = {"server_port": 8000}
    tabs.build_server_tab(app, Mock())
    app.server_port_var.set(edit)

    App._save_server_port(app)

    assert app.app_config["server_port"] == 8000


def test_exit_saves_typed_port_even_without_a_focus_change(server_port):
    app, _bindings, saved = server_port
    app.geometry = lambda: "900x700+0+0"
    app.attributes = lambda _name: 0  # asked on Linux
    app.server_port_var.value = "9000"
    App._save_window_geometry(app)
    assert saved[-1]["server_port"] == 9000
