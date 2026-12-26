"""An idle window must not be repainted: ``App.refresh()`` writes nothing that has not changed.

``App.loop()`` runs ``refresh()`` every 500 ms. The empty-state headline used to be written
into its ``StringVar`` on every round even when the text was the same. A variable write fires
the label's trace and redraws it, and on macOS (aqua) that kept the whole window busy: an
idle app used about 38% of a core (plain Tk idles near 0.2%).

The tests run the real ``App.refresh`` on a bare ``App`` (no ``__init__``: no services, config
or tray) with the real empty-state widgets, and count variable writes and widget
``configure`` calls over repeated rounds with an unchanged state.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from typing import Any

import pytest

from app.app import App
from app.widgets import tabs


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Every Variable.set, configure, pack/pack_forget, Treeview insert/delete and ttk state call."""
    seen: list[tuple[str, str]] = []
    orig_set = tk.Variable.set
    orig_configure = tk.Misc._configure  # type: ignore[attr-defined]

    def counting_set(self: tk.Variable, value: Any) -> None:
        seen.append(("var.set", str(self)))
        orig_set(self, value)

    def counting_configure(self: tk.Misc, cmd: Any, cnf: Any, kw: Any) -> Any:
        seen.append(("configure", str(self)))
        return orig_configure(self, cmd, cnf, kw)

    def counting_geometry(name: str) -> Any:
        orig = getattr(tk.Pack, name)

        def call(self: tk.Misc, *args: Any, **kw: Any) -> Any:
            seen.append((name, str(self)))
            return orig(self, *args, **kw)

        return call

    def counting_method(cls: Any, name: str, label: str) -> Any:
        orig = getattr(cls, name)

        def call(self: Any, *args: Any, **kw: Any) -> Any:
            seen.append((label, str(self)))
            return orig(self, *args, **kw)

        return call

    for cls, name in (
        (ttk.Treeview, "insert"), (ttk.Treeview, "delete"), (ttk.Widget, "state"),
    ):
        monkeypatch.setattr(cls, name, counting_method(cls, name, f"{cls.__name__}.{name}"))
    # pack, configure and config are aliases of pack_configure; forget of pack_forget.
    for alias in ("pack", "pack_configure", "pack_forget", "forget"):
        monkeypatch.setattr(tk.Pack, alias, counting_geometry(alias))
    monkeypatch.setattr(tk.Variable, "set", counting_set)
    monkeypatch.setattr(tk.Misc, "_configure", counting_configure)
    return seen


@pytest.fixture
def bare_app(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A real Tk root of class App, with the widgets refresh() touches and nothing else."""
    root = App.__new__(App)
    tk.Tk.__init__(root)
    root.withdraw()
    tree = ttk.Treeview(root, columns=("file", "status", "language", "time"))
    tree.pack()
    drop_zone = ttk.LabelFrame(root)
    drop_zone.pack()
    empty_state = ttk.Frame(drop_zone)
    browse_row = ttk.Frame(drop_zone)
    browse_row.pack()
    headline = tk.StringVar(master=root)
    ttk.Label(empty_state, textvariable=headline).pack()
    buttons = {key: ttk.Button(root, text=key) for key in tabs.QUEUE_ACTION_KEYS}
    root.queue_empty_state = ttk.Frame(root)
    root.queue_filled = ttk.Frame(root)
    root.queue_filled.pack()
    root.tree = tree
    root.row_map = {}
    root.queue = []
    root.download_queue = []
    root._base_title = "Whisper Transcriber Suite"
    root.tray = None
    root._closing = False
    root.queue_action_buttons = buttons
    root.transcribe_empty_state = empty_state
    root.transcribe_browse_row = browse_row
    root.transcribe_empty_headline_var = headline
    root.transcribe_has_sample = True
    root._dnd_ready = False
    monkeypatch.setattr("app.app.win_taskbar.sync", lambda _root: None)
    try:
        yield root
    finally:
        root.destroy()


def test_queue_names_are_shaped_even_before_measurement(bare_app: Any) -> None:
    from app import rtl_shaping
    from core.task import TranscriptionTask

    if not rtl_shaping.applies():
        pytest.skip("Tk shapes names natively or shaping unavailable")
    names = [f"گفتگو {i}.wav" for i in range(85)]
    bare_app.queue = [TranscriptionTask(name) for name in names]
    bare_app.tree.column("file", width=400)
    for _ in range(2):
        bare_app.refresh()
        for iid, name in zip(bare_app.tree.get_children(), names, strict=True):
            assert bare_app.tree.set(iid, "file") == rtl_shaping.screen(name)
            assert bare_app.row_map[iid].file_path == name


def test_refresh_with_an_empty_queue_writes_nothing_after_the_first_round(
    bare_app: Any, writes: list[tuple[str, str]]
) -> None:
    bare_app.refresh()
    assert bare_app.transcribe_empty_headline_var.get()  # the first round filled it in
    writes.clear()

    bare_app.refresh()
    bare_app.refresh()

    assert writes == []


def test_refresh_still_updates_the_headline_when_its_text_changes(
    bare_app: Any, writes: list[tuple[str, str]]
) -> None:
    bare_app.refresh()
    writes.clear()

    bare_app._dnd_ready = True  # drag and drop became ready: the headline must follow
    bare_app.refresh()

    assert [kind for kind, _ in writes] == ["var.set"]
    assert bare_app.transcribe_empty_headline_var.get().startswith("Drop a file here")


def test_sync_empty_state_writes_the_headline_once_while_nothing_changes() -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        var = tk.StringVar(master=root)
        drop_zone = ttk.Frame(root)
        drop_zone.pack()
        host = SimpleNamespace(
            queue=[],
            _dnd_ready=False,
            transcribe_has_sample=True,
            transcribe_empty_state=ttk.Frame(drop_zone),
            transcribe_browse_row=ttk.Frame(drop_zone),
            transcribe_empty_headline_var=var,
        )
        host.transcribe_browse_row.pack()
        written: list[str] = []
        var.trace_add("write", lambda *_: written.append(var.get()))

        for _ in range(4):
            tabs.sync_transcribe_empty_state(host)  # type: ignore[arg-type]

        assert written == ["Pick a file, paste a link, or try the sample"]
    finally:
        root.destroy()


def test_queue_empty_state_is_not_repacked_while_the_queue_stays_empty(
    bare_app: Any, writes: list[tuple[str, str]]
) -> None:
    bare_app.refresh()
    writes.clear()

    for _ in range(3):
        bare_app.refresh()

    assert [w for w in writes if w[0].startswith(("pack", "forget"))] == []
    assert bare_app.queue_empty_state.winfo_manager() == "pack"
    assert bare_app.queue_filled.winfo_manager() == ""


def test_queue_empty_state_follows_the_queue(bare_app: Any) -> None:
    task = SimpleNamespace(
        file_path="a.mp4", status="finished", progress=100, detected_language="",
        language_probability=0.0, language=None, start_time=1.0, end_time=2.0,
    )
    bare_app.fmt_time = lambda _t: "0:01"
    bare_app.refresh()
    assert bare_app.queue_empty_state.winfo_manager() == "pack"
    assert bare_app.queue_filled.winfo_manager() == ""

    bare_app.queue.append(task)
    bare_app.refresh()
    bare_app.refresh()
    assert bare_app.queue_empty_state.winfo_manager() == ""
    assert bare_app.queue_filled.winfo_manager() == "pack"

    bare_app.queue.clear()
    bare_app.refresh()
    assert bare_app.queue_empty_state.winfo_manager() == "pack"
    assert bare_app.queue_filled.winfo_manager() == ""


def _finished_task(name: str = "a.mp4") -> Any:
    return SimpleNamespace(
        file_path=name, status="finished", progress=100, detected_language="",
        language_probability=0.0, language=None, start_time=1.0, end_time=2.0,
    )


def test_refresh_with_a_finished_row_rebuilds_nothing_while_it_is_unchanged(
    bare_app: Any, writes: list[tuple[str, str]]
) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    bare_app.queue.append(_finished_task())
    bare_app.refresh()
    assert len(bare_app.tree.get_children()) == 1
    writes.clear()

    for _ in range(3):
        bare_app.refresh()

    assert writes == []  # no tree delete/insert, no button state, no variable, no geometry


def test_refresh_rebuilds_when_a_row_changes_and_keeps_the_selection(bare_app: Any) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    first, second = _finished_task("a.mp4"), _finished_task("b.mp4")
    bare_app.queue.extend([first, second])
    bare_app.refresh()
    (iid_a, iid_b) = bare_app.tree.get_children()
    bare_app.tree.selection_set(iid_b)

    second.status = "error"  # a visible change: the status text differs
    bare_app.refresh()

    shown = [bare_app.tree.item(i, "values")[1] for i in bare_app.tree.get_children()]
    assert len(shown) == 2 and shown[0] != shown[1]
    assert bare_app._selected_tasks() == [second]
    assert [bare_app.row_map[i] for i in bare_app.tree.get_children()] == [first, second]


def test_refresh_rebuilds_after_the_tree_was_emptied_behind_its_back(bare_app: Any) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    bare_app.queue.append(_finished_task())
    bare_app.refresh()
    bare_app.tree.delete(*bare_app.tree.get_children())

    bare_app.refresh()

    assert len(bare_app.tree.get_children()) == 1
    assert list(bare_app.row_map.values()) == bare_app.queue


def test_replacing_a_task_by_an_identical_looking_one_rebuilds_and_remaps(bare_app: Any) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    old_task = _finished_task("a.mp4")
    bare_app.queue.append(old_task)
    bare_app.refresh()

    new_task = _finished_task("a.mp4")  # same text in every cell, a different object
    bare_app.queue[0] = new_task
    bare_app.refresh()

    (iid,) = bare_app.tree.get_children()
    assert bare_app.row_map[iid] is new_task


def test_a_change_of_only_the_row_tags_rebuilds(
    bare_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    bare_app.queue.append(_finished_task("a.mp4"))
    tags = [("tag_a",)]
    monkeypatch.setattr(
        "app.app.script_fonts.tree_row_tags", lambda *_a, **_k: tags[0]
    )
    bare_app.refresh()
    (iid,) = bare_app.tree.get_children()
    assert tuple(bare_app.tree.item(iid, "tags")) == ("tag_a",)

    tags[0] = ("tag_b",)  # e.g. the script font became available; the text is unchanged
    bare_app.refresh()

    (iid,) = bare_app.tree.get_children()
    assert tuple(bare_app.tree.item(iid, "tags")) == ("tag_b",)


def test_keyboard_focus_stays_on_the_same_task_across_a_rebuild(bare_app: Any) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    first, second, third = (_finished_task(n) for n in ("a.mp4", "b.mp4", "c.mp4"))
    bare_app.queue.extend([first, second, third])
    bare_app.refresh()
    ids = bare_app.tree.get_children()
    bare_app.tree.focus(ids[1])

    second.status = "error"  # forces a rebuild
    bare_app.refresh()

    focused = bare_app.tree.focus()
    assert focused and bare_app.row_map[focused] is second


def test_focus_is_left_alone_when_the_focused_task_leaves_the_queue(bare_app: Any) -> None:
    bare_app.fmt_time = lambda _t: "0:01"
    first, second = _finished_task("a.mp4"), _finished_task("b.mp4")
    bare_app.queue.extend([first, second])
    bare_app.refresh()
    bare_app.tree.focus(bare_app.tree.get_children()[1])

    bare_app.queue.remove(second)
    bare_app.refresh()

    focused = bare_app.tree.focus()
    assert focused == "" or bare_app.row_map[focused] is first
