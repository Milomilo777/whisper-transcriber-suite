"""Cyclic garbage collection on the window's thread only, for the desktop app's process.

CPython runs an automatic collection on whichever thread happens to allocate. In this process that
is often a worker thread, and a cycle can hold a ``tk.Variable``, a font or an image: their
``__del__`` calls Tcl, which then waits for the window's thread (a freeze when that thread waits
for something the worker holds), and a Tcl interpreter freed there aborts the process
("Tcl_AsyncDelete: async handler deleted by the wrong thread").

:class:`TkCollector` therefore switches the automatic collection off and collects from a repeating
``after`` at CPython's own thresholds. A ``gc.collect()`` made by another thread (a model being
unloaded) is remembered and done by the next tick. Only ``app.run`` starts it: the command line,
the server without a window and the worker processes keep Python's normal collection.
"""
from __future__ import annotations

import gc
import logging
import threading
import time
import tkinter as tk
from collections.abc import Callable

from core._gc_import_guard import collect_outside_imports

logger = logging.getLogger(__name__)

TICK_MS = 250
#: A full collection stops the window for its whole duration, so it may take at most this share of
#: the time, and one that nobody asked for comes at most every FULL_EVERY_S seconds.
FULL_SHARE = 0.01
FULL_EVERY_S = 30.0


class TkCollector:
    """Use from one thread, the one that owns the window: ``start``, ``attach``, ``stop``."""

    def __init__(self) -> None:
        self._thread = 0
        self._was_enabled = False
        self._real: Callable[..., int] = gc.collect
        self._routed: Callable[..., int] | None = None
        self._root: tk.Misc | None = None
        self._after_id = ""
        self._requested = False
        self._full_at = 0.0  # time.monotonic() of the end of the last full collection
        self._full_cost = 0.0

    def start(self) -> None:
        """Switch the automatic collection off; call before any other thread can create widgets."""
        self._thread = threading.get_ident()
        self._was_enabled = gc.isenabled()
        self._real = gc.collect
        self._routed = self._collect  # one bound method object, to recognise it in stop()
        gc.collect = self._routed
        gc.disable()
        # The imported modules are most of what a full collection would look at, and they stay
        # until the process ends: leave them out.
        gc.freeze()
        self._full_at = time.monotonic()

    def attach(self, root: tk.Misc) -> None:
        """Collect from ``root``'s event loop from now on."""
        self._root = root
        self._after_id = root.after(TICK_MS, self._tick)

    def stop(self) -> None:
        """Free what is left on this thread, then restore the state :meth:`start` found."""
        root, self._root = self._root, None
        if root is not None:
            try:
                root.after_cancel(self._after_id)
            except tk.TclError:
                pass  # the window is gone, and its timers with it
        if gc.collect is self._routed:
            gc.collect = self._real
        gc.unfreeze()
        self._real()
        if self._was_enabled:
            gc.enable()

    def _collect(self, generation: int = 2) -> int:
        """``gc.collect`` while this runs."""
        if threading.get_ident() == self._thread:
            return self._real(generation)
        self._requested = True
        return 0

    def _due(self) -> int | None:
        """The generation to collect now, by the rules of CPython's automatic collection."""
        new, young, middle = gc.get_count()
        limit, young_limit, middle_limit = gc.get_threshold()
        waited = time.monotonic() - self._full_at
        if waited >= self._full_cost / FULL_SHARE and (
                self._requested or limit and middle > middle_limit and waited >= FULL_EVERY_S):
            return 2
        if not limit or new <= limit:
            return None
        # Between two ticks a busy thread allocates what CPython would have split into many
        # collections of generation 0, so a large count alone also means generation 1.
        return 1 if young > young_limit or new > limit * young_limit else 0

    def _tick(self) -> None:
        root = self._root
        if root is None:
            return
        try:
            if gc.isenabled():
                gc.disable()  # a library ended its own gc.disable() with an unconditional enable()
            generation = self._due()
            if generation is not None:
                self._run(generation)
        except Exception:  # noqa: BLE001 - without the next tick nothing would be collected again
            logger.exception("Garbage collection tick failed")
        finally:
            self._after_id = root.after(TICK_MS, self._tick)

    def _run(self, generation: int) -> None:
        started = time.monotonic()
        asked, self._requested = self._requested, False
        if not collect_outside_imports(lambda: self._real(generation)):
            self._requested = asked  # a heavy import runs: the next tick tries again
        elif generation == 2:
            self._full_at = time.monotonic()
            self._full_cost = self._full_at - started
            logger.debug("Full garbage collection: %.0f ms", self._full_cost * 1000)
        elif asked:
            self._requested = True
