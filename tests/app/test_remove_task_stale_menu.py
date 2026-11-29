"""Removing a task whose status drifted while a context menu was open.

The right-click menus (menu_row, _bulk_task_menu) decide their entries from
the status at popup time, and tk_popup keeps the Tk poll loop running while
the menu is up — so a row that read "waiting" then can already be "running"
on a worker when its Remove item is clicked. Removing a task a live worker
holds would drop its row while the run continues, with no way to cancel it
(the same mid-popup drift cancel()/pause()/resume() already guard against).
"""

import types

import app.app as app_mod


def _fake_app(queue: list, log=None) -> types.SimpleNamespace:
    fake = types.SimpleNamespace(
        queue=queue,
        log=log or (lambda *_a, **_k: None),
        refresh=lambda: None,
        refresh_download_queue=lambda: None,
    )
    fake._release_waiting_download = (
        app_mod.App._release_waiting_download.__get__(fake, app_mod.App)
    )
    fake.remove_task = app_mod.App.remove_task.__get__(fake, app_mod.App)
    return fake


def test_remove_skips_a_task_that_started_while_the_menu_was_open() -> None:
    """A "waiting" row dispatched to a worker while the menu was up stays."""
    task = types.SimpleNamespace(status="running", file_path="clip.mp4",
                                 source_download=None)
    fake = _fake_app([task])
    fake.remove_task(task)
    assert fake.queue == [task]


def test_remove_skips_a_paused_task_a_worker_holds() -> None:
    task = types.SimpleNamespace(status="paused", file_path="clip.mp4",
                                 source_download=None)
    fake = _fake_app([task])
    fake.remove_task(task)
    assert fake.queue == [task]


def test_remove_still_works_for_waiting_and_terminal() -> None:
    waiting = types.SimpleNamespace(status="waiting", file_path="a.mp4",
                                    source_download=None)
    finished = types.SimpleNamespace(status="finished", file_path="b.mp4",
                                     source_download=None)
    fake = _fake_app([waiting, finished])
    fake.remove_task(waiting)
    fake.remove_task(finished)
    assert fake.queue == []


def test_remove_skipped_task_is_logged() -> None:
    lines: list[str] = []
    task = types.SimpleNamespace(status="running", file_path="clip.mp4",
                                 source_download=None)
    fake = _fake_app([task], log=lines.append)
    fake.remove_task(task)
    assert lines and "clip.mp4" in lines[0]
