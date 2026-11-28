"""A caption-only run's terminal error must carry its run generation.

Every other terminal producer in DownloadService posts through
``_post_terminal`` so ``_dispatch_event`` can drop the event of a run that
a pause + fast-resume has superseded. The "none of the selected output
formats could be produced" error used a plain tuple with no generation,
so an event of a stale run flipped the fresh run's row to "error" and
released the download slot it holds.
"""
from __future__ import annotations

import queue
import types

import pytest

pytest.importorskip("tkinter")

from app.services.download_service import DownloadService
from app.domain.tasks import VideoDownloadTask


class _Var:
    def __init__(self, value: str = "") -> None:
        self._v = value

    def get(self) -> str:
        return self._v

    def set(self, v) -> None:  # noqa: ANN001
        self._v = str(v)


def test_stale_caption_only_error_is_dropped_by_the_poll(monkeypatch):
    app = types.SimpleNamespace(
        download_events=queue.Queue(),
        subtitle_status_var=_Var(""),
        app_config={"output_formats": ["docx"]},  # docx is never convertible here
        download_queue=[],
        log=lambda _line: None,
        download_current=None,
        process_queue=lambda: None,
    )
    svc = DownloadService.__new__(DownloadService)
    svc.app = app  # type: ignore[attr-defined]
    svc._fetch_subtitles = lambda task, lang, run_generation=None: ([r"C:\dl\ep.vtt"], False, 0)

    task = VideoDownloadTask(
        "https://youtube.example/v", r"C:\dl", "Captions only (en)",
        {"mode": "Captions", "audio": None, "video": None, "output": ""},
        "v (captions only)", subtitles_enabled=True, subtitle_lang="en",
        caption_only=True, caption_kind="manual",
    )
    task.status = "running"
    task._run_generation = 5

    real_put = app.download_events.put

    def put(event):  # noqa: ANN001
        # A pause + fast-resume lands while this stale run is between its
        # last ownership re-check and its terminal report.
        if isinstance(event, tuple) and event[0] == "log" and "caption-only shortcut" in str(event[2]):
            task._run_generation = 6
        real_put(event)

    app.download_events.put = put
    monkeypatch.setattr("core.convert.parse_to_segments", lambda _path: [])

    svc._run_caption_only_task(task, run_generation=5)

    # Drain the queue exactly like DownloadService.poll does (a plain tuple
    # carries no generation, a _RunEvent does).
    while True:
        try:
            event = app.download_events.get_nowait()
        except queue.Empty:
            break
        kind, ev_task, payload = event
        if kind in ("done", "done_full", "error"):
            svc._dispatch_event(app, kind, ev_task, payload,
                                generation=getattr(event, "generation", None))

    assert task.status != "error", task.status
