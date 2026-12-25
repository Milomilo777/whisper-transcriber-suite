"""The guard of tests/conftest.py against a Tk window freed on a worker thread, which ends the process."""
from __future__ import annotations

import threading
import tkinter as tk

import pytest


def test_a_busy_worker_does_not_free_the_window_of_a_finished_test() -> None:
    class Holder:
        pass

    holder = Holder()
    try:
        holder.root = tk.Tk()  # type: ignore[attr-defined]
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    holder.me = holder  # type: ignore[attr-defined]  # only the garbage collector can free it
    holder.root.destroy()  # type: ignore[attr-defined]
    del holder

    kept: list[list[int]] = []
    worker = threading.Thread(target=lambda: kept.extend([n] for n in range(200_000)))
    worker.start()
    worker.join()
    assert len(kept) == 200_000
