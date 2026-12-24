"""The desktop app collects reference cycles on the window's thread only (app/tk_gc.py)."""
from __future__ import annotations

import gc
import threading
import time
import tkinter as tk
from types import SimpleNamespace
from typing import Any

import pytest

from app import tk_gc
from app.tk_gc import TkCollector
from core import _gc_import_guard as guard


@pytest.fixture(autouse=True)
def normal_gc():
    """Each test starts with, and must leave, Python's own state."""
    real, limits, frozen = gc.collect, gc.get_threshold(), gc.get_freeze_count()
    gc.enable()
    yield
    assert gc.isenabled() and gc.collect is real and gc.get_threshold() == limits
    assert gc.get_freeze_count() <= frozen  # Python itself starts with a few


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"no display: {error}")
    window.withdraw()
    yield window
    window.destroy()


@pytest.fixture
def collector():
    made = TkCollector()
    made.start()
    yield made
    made.stop()


def _worker(work: Any) -> None:
    thread = threading.Thread(target=work)
    thread.start()
    thread.join(20)
    assert not thread.is_alive()


def _pump(root: tk.Tk, done: Any, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        root.update()
        time.sleep(0.005)


class _Variable(tk.StringVar):
    freed_on: list[int] = []

    def __del__(self) -> None:
        self.freed_on.append(threading.get_ident())
        super().__del__()


def _drop_variable_cycle(root: tk.Tk) -> None:
    """A cycle that holds a Tk variable, dropped by a worker that then allocates a lot."""
    holder: list[Any] = [SimpleNamespace(variable=_Variable(root))]
    holder[0].itself = holder[0]

    def work() -> None:
        holder.clear()
        keep = [[] for _ in range(200_000)]  # the automatic collection would run here
        del keep

    _worker(work)


def test_a_variable_dropped_by_a_worker_is_freed_on_the_window_thread(root, collector):
    _Variable.freed_on.clear()
    collector.attach(root)
    _drop_variable_cycle(root)
    assert _Variable.freed_on == []  # no collection on the worker
    _worker(lambda: gc.collect())  # an explicit one is handed over as well
    assert _Variable.freed_on == []
    _pump(root, lambda: _Variable.freed_on)
    assert _Variable.freed_on == [threading.get_ident()]


def test_allocations_alone_make_the_window_thread_collect(root, collector):
    collector.attach(root)
    _Variable.freed_on.clear()
    holder = SimpleNamespace(variable=_Variable(root))
    holder.itself = holder
    del holder
    kept: list[Any] = []
    _worker(lambda: kept.extend([] for _ in range(2_000)))
    _pump(root, lambda: _Variable.freed_on)
    assert _Variable.freed_on == [threading.get_ident()]


def test_cycles_of_a_busy_worker_do_not_pile_up(root, collector):
    """A long job that makes garbage all the time stays at a bounded amount of memory."""
    collector.attach(root)
    alive = 0
    most = 0
    made = 0
    lock = threading.Lock()
    stop = threading.Event()

    class Node:
        def __init__(self) -> None:
            nonlocal alive, made, most
            self.me = self
            with lock:
                alive += 1
                made += 1
                most = max(most, alive)

        def __del__(self) -> None:
            nonlocal alive
            alive -= 1  # only ever on this one thread, with the worker holding no lock

    def work() -> None:
        while not stop.is_set():
            for _ in range(200):
                Node()
            time.sleep(0.002)

    thread = threading.Thread(target=work)
    thread.start()
    try:
        _pump(root, lambda: False, 3.0)
    finally:
        stop.set()
        thread.join()
    assert made > 5_000
    assert most < made * 0.8, (made, most)


def test_stop_restores_what_start_found_and_frees_the_rest():
    real = gc.collect
    for enabled in (True, False):
        (gc.enable if enabled else gc.disable)()
        collector = TkCollector()
        collector.start()
        assert not gc.isenabled() and gc.collect is not real
        freed: list[int] = []

        class Node:
            def __del__(self) -> None:
                freed.append(threading.get_ident())

        node: Any = Node()
        node.me = node
        del node
        collector.stop()
        assert gc.isenabled() is enabled and gc.collect is real
        assert freed == [threading.get_ident()]
    gc.enable()


def test_stop_works_after_the_window_was_destroyed(collector):
    try:
        window = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"no display: {error}")
    collector.attach(window)
    window.destroy()


def test_no_collection_during_a_guarded_import(collector):
    """ADR 0008: a collection in the middle of a heavy import crashed the process."""
    ran: list[int] = []
    real = collector._real
    collector._real = lambda generation=2: ran.append(generation) or 0
    collector._requested = True
    inside, leave = threading.Event(), threading.Event()

    def importing() -> None:
        with guard.gc_disabled_import():
            inside.set()
            leave.wait(20)

    thread = threading.Thread(target=importing)
    thread.start()
    assert inside.wait(20)
    collector._run(2)
    with_import = list(ran)
    leave.set()
    thread.join()
    with guard.gc_disabled_import():  # nested in this thread: the lock alone would not tell
        collector._run(2)
    assert with_import == [] and ran == [] and collector._requested
    collector._run(2)
    assert ran == [2] and not collector._requested
    collector._real = real


def test_a_library_that_enables_collection_is_overruled(root, collector):
    collector.attach(root)
    gc.enable()
    _pump(root, lambda: not gc.isenabled())
    assert not gc.isenabled()


def test_an_expensive_full_collection_waits_for_its_share_of_the_time(collector, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(tk_gc, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(tk_gc.gc, "get_count", lambda: (0, 0, 0))
    collector._full_at, collector._full_cost = now[0], 0.2
    collector._requested = True
    now[0] += 0.2 / tk_gc.FULL_SHARE - 1
    assert collector._due() is None
    now[0] += 2
    assert collector._due() == 2


@pytest.mark.parametrize("count, generation", [
    ((10, 99, 0), None), ((701, 0, 0), 0), ((701, 11, 0), 1), ((8_000, 0, 0), 1), ((10, 0, 11), 2)])
def test_the_thresholds_are_pythons_own(collector, monkeypatch, count, generation):
    collector._full_at -= tk_gc.FULL_EVERY_S + 1
    with monkeypatch.context() as patch:
        patch.setattr(tk_gc.gc, "get_count", lambda: count)
        patch.setattr(tk_gc.gc, "get_threshold", lambda: (700, 10, 10))
        assert collector._due() == generation
        patch.setattr(tk_gc.gc, "get_threshold", lambda: (0, 10, 10))  # switched off by hand
        assert collector._due() is None


def test_only_the_window_app_uses_it():
    import re
    from pathlib import Path

    top = Path(tk_gc.__file__).resolve().parents[1]
    users = [p.relative_to(top).as_posix() for base in ("app", "core") for p in (top / base).rglob("*.py")
             if re.search(r"\bTkCollector\(", p.read_text(encoding="utf-8"))]
    assert users == ["app/__init__.py"] and "tk_gc" not in (top / "gui.py").read_text(encoding="utf-8")
