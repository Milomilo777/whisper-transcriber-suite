"""App._drain_main_calls must keep draining while a drained call runs a nested Tk loop.

A Transcribe continued after the input check runs inside the drain
(``_run_input_check`` posts ``done``), waits for the model in the loading
dialog's ``wait_window``, and the ready handler closes that dialog through
``post_to_main``. When the drain re-armed itself only after its callables
returned, that close call never ran and the dialog spun until Cancel.

Tk-free: a fake ``self`` whose ``after`` records callbacks and whose nested
"event loop" runs the recorded ones, the way Tk's ``wait_window`` would.
"""
from __future__ import annotations

import types
from queue import Queue
from typing import Any, Callable


def _fake_app() -> types.SimpleNamespace:
    from app import app as app_module

    fake = types.SimpleNamespace(_closing=False, _main_thread_calls=Queue(), scheduled=[])

    def after(_ms: int, fn: Callable[[], None]) -> str:
        fake.scheduled.append(fn)
        return f"after#{len(fake.scheduled)}"

    def pump_once() -> None:
        """One pass of a nested event loop: run what is due now."""
        due, fake.scheduled = fake.scheduled, []
        for fn in due:
            fn()

    fake.after = after
    fake.pump_once = pump_once
    fake.post_to_main = fake._main_thread_calls.put_nowait
    fake._drain_main_calls = lambda: app_module.App._drain_main_calls(fake)  # type: ignore[arg-type]
    return fake


def test_a_call_posted_during_a_nested_loop_still_runs() -> None:
    fake = _fake_app()
    seen: list[str] = []

    def wait_like_the_loading_dialog() -> None:
        # The ready handler posts the dialog's close while the caller waits.
        fake.post_to_main(lambda: seen.append("dialog closed"))
        for _ in range(5):  # wait_window: keep serving events until closed
            if seen:
                break
            fake.pump_once()
        seen.append("wait returned")

    fake.post_to_main(wait_like_the_loading_dialog)
    fake._drain_main_calls()

    assert seen == ["dialog closed", "wait returned"]


def test_exactly_one_drain_stays_scheduled() -> None:
    fake = _fake_app()
    fake.post_to_main(lambda: None)
    fake._drain_main_calls()
    assert len(fake.scheduled) == 1
    fake.pump_once()
    assert len(fake.scheduled) == 1


def test_closing_stops_the_drain() -> None:
    fake = _fake_app()
    ran: list[Any] = []
    fake._closing = True
    fake.post_to_main(lambda: ran.append(1))
    fake._drain_main_calls()
    assert ran == [] and fake.scheduled == []


def test_calls_after_one_that_starts_the_shutdown_do_not_run() -> None:
    fake = _fake_app()
    ran: list[str] = []

    def start_shutdown() -> None:
        ran.append("shutdown")
        fake._closing = True

    fake.post_to_main(start_shutdown)
    fake.post_to_main(lambda: ran.append("late"))
    fake._drain_main_calls()
    assert ran == ["shutdown"]
