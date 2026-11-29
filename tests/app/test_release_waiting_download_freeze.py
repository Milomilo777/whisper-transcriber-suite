"""Releasing a download row from its waiting transcription freezes its Time column.

A download that finished with auto-transcribe on is re-stamped "transcribing"
with ``end_time = None`` so the Elapsed column keeps running while the linked
transcription is queued or loads the model. When that transcription is cancelled
or removed before it ever reached a worker, ``App._release_waiting_download``
puts the row back to "finished" -- but it did not freeze ``end_time``, so
``fmt_time`` (``time.time() - start_time`` while ``end_time`` is None) kept the
FINISHED row's Time column counting for the rest of the session. Every sibling
path freezes it there (cancel_download, pause_download, the hand-off timeout,
the subtitled-video chain end); this is the one release that forgot.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from app.app import App


def _released_download_row() -> tuple[SimpleNamespace, SimpleNamespace]:
    """A "transcribing" download row linked to a still-waiting transcription."""
    dl = SimpleNamespace(
        status="transcribing", end_time=None, make_subbed_video=False,
        transcription_task=None, start_time=time.time() - 30,
    )
    task = SimpleNamespace(status="cancelled", source_download=dl)
    dl.transcription_task = task
    return dl, task


def test_release_waiting_download_freezes_the_elapsed_column() -> None:
    dl, task = _released_download_row()
    app = SimpleNamespace(refresh_download_queue=lambda: None)

    App._release_waiting_download(app, task)  # type: ignore[arg-type]

    assert dl.status == "finished"
    assert dl.end_time is not None, (
        "a finished download row must freeze its Time column, not keep counting"
    )


def test_release_waiting_download_keeps_a_frozen_end_time() -> None:
    dl, task = _released_download_row()
    dl.end_time = time.time() - 5  # cancelled while the chain ended earlier
    app = SimpleNamespace(refresh_download_queue=lambda: None)

    App._release_waiting_download(app, task)  # type: ignore[arg-type]

    assert dl.status == "finished"
    assert dl.end_time == dl.end_time  # unchanged: never re-stamp a frozen clock
