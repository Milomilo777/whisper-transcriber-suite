"""Hardest edge cases for the async transcribe-after-download enqueue.

``App.enqueue_transcription_from_download`` runs on the Tk main thread
(the download-complete handler) and must NOT block while the Whisper
model loads — a synchronous wait there froze the whole UI. It spawns a
worker if none is alive and polls ``ready_workers()`` with ``after()``.

These tests drive the *real* method with a duck-typed ``self`` so no Tk
root or worker subprocess is created: a fake ``after`` records pending
callbacks the test pumps by hand, and a fake service flips readiness on
demand.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

pytest.importorskip("tkinter")

from app.app import App


class _FakeAfter:
    """Stand-in for tk.Misc.after — records callbacks, runs on demand."""

    def __init__(self) -> None:
        self.pending: list = []

    def __call__(self, _ms, cb):
        self.pending.append(cb)
        return f"after#{len(self.pending)}"

    def pump(self) -> None:
        """Run every currently-pending callback once (they may reschedule)."""
        batch, self.pending = self.pending, []
        for cb in batch:
            cb()


class _FakeService:
    def __init__(self, *, ready: bool = False, active: bool = False) -> None:
        self._ready = ready
        self._active = active
        self.spawns = 0

    def ready_workers(self):
        return [object()] if self._ready else []

    def model_load_pending(self):
        return self._active

    def start_worker(self, temporary: bool = False) -> None:
        self.spawns += 1
        self._active = True


class _FakeApp:
    def __init__(self, svc: _FakeService, after: _FakeAfter) -> None:
        self.transcription_service = svc
        self.after = after
        self.queue: list = []
        self.logs: list[str] = []
        self.refreshed = 0

    def log(self, msg: str) -> None:
        self.logs.append(msg)

    def refresh(self) -> None:
        self.refreshed += 1

    def refresh_download_queue(self) -> None:
        pass

    def _warn_english_only(self, language, name) -> None:
        pass

    def _model_bytes_present(self) -> bool:
        return True

    # Bind the real helper so these tests exercise the actual scheduling
    # logic that enqueue_transcription_from_download now delegates to.
    _when_worker_ready = App._when_worker_ready
    # ... and the real duplicate-job guard the enqueue must consult.
    _active_dup_in_queue = App._active_dup_in_queue


def _call(app: _FakeApp) -> None:
    App.enqueue_transcription_from_download(app, "/tmp/clip.mp4", "en")  # type: ignore[arg-type]


def test_download_changed_between_delivery_and_enqueue_is_not_adopted(tmp_path):
    from app.services import download_service as ds

    app = _FakeApp(_FakeService(ready=True), _FakeAfter())
    path = tmp_path / "movie.mp4"
    path.write_bytes(b"our download")
    source = SimpleNamespace(status="transcribing", completed_media={
        ds.download_guard.norm(str(path)): ds._media_stamp(str(path)),
    })
    path.write_bytes(b"another take with different length")
    App.enqueue_transcription_from_download(app, str(path), "en", source_download=source)
    assert not app.queue
    assert any("changed" in line for line in app.logs)


def test_enqueue_immediate_when_worker_ready():
    svc = _FakeService(ready=True)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    assert len(app.queue) == 1       # enqueued synchronously
    assert svc.spawns == 0           # reused the ready worker
    assert after.pending == []       # no polling scheduled


def test_enqueue_spawns_worker_then_enqueues_when_ready():
    svc = _FakeService(ready=False, active=False)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    assert svc.spawns == 1           # spawned exactly one worker
    assert app.queue == []           # not enqueued yet — model loading
    assert len(after.pending) == 1   # polling scheduled (no blocking)
    svc._ready = True                # model finished loading
    after.pump()
    assert len(app.queue) == 1
    assert app.refreshed == 1


def test_enqueue_reuses_in_flight_worker_without_second_spawn():
    svc = _FakeService(ready=False, active=True)  # a worker is already loading
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    assert svc.spawns == 0           # don't spawn a duplicate
    assert len(after.pending) == 1


@pytest.mark.parametrize("unavailable", ["shutdown_process", "transport_failed"])
def test_enqueue_replaces_a_worker_that_cannot_finish_loading(monkeypatch, unavailable):
    from app.services.transcription_service import TranscriptionService

    after = _FakeAfter()
    app = _FakeApp(_FakeService(), after)
    old = SimpleNamespace(poll=lambda: None)
    new = {"process": SimpleNamespace(poll=lambda: None), "ready": False}
    app.workers = [
        {"process": old, "ready": False,
         unavailable: old if unavailable == "shutdown_process" else True},
    ]
    service = TranscriptionService(app)
    monkeypatch.setattr(service, "start_worker", lambda **_kw: app.workers.append(new))
    app.transcription_service = service

    _call(app)
    assert app.workers[1:] == [new]
    assert not app.queue
    new["ready"] = True
    after.pump()
    assert [task.file_path for task in app.queue] == ["/tmp/clip.mp4"]


def test_enqueue_waits_for_a_scheduled_worker_restart(monkeypatch):
    from app.services.transcription_service import TranscriptionService

    after = _FakeAfter()
    app = _FakeApp(_FakeService(), after)
    worker = {"process": None, "ready": False, "restart_ticket": object()}
    app.workers = [worker]
    service = TranscriptionService(app)
    monkeypatch.setattr(service, "start_worker", lambda **_kw: pytest.fail("restart already scheduled"))
    app.transcription_service = service

    _call(app)
    after.pump()
    assert not app.queue and len(after.pending) == 1
    worker.pop("restart_ticket")
    worker.update(process=SimpleNamespace(poll=lambda: None), ready=True)
    after.pump()
    assert [task.file_path for task in app.queue] == ["/tmp/clip.mp4"]


def test_enqueue_keeps_polling_until_ready():
    svc = _FakeService(ready=False, active=False)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    for _ in range(3):               # several poll cycles, still loading
        assert app.queue == []
        assert len(after.pending) == 1
        after.pump()
    svc._ready = True
    after.pump()
    assert len(app.queue) == 1


def test_enqueue_drops_task_on_load_timeout(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])
    svc = _FakeService(ready=False, active=False)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)                       # deadline = 1000 + HEADLESS_READY_TIMEOUT_S
    clock["t"] = 1000.0 + 10_000.0   # jump well past the timeout
    after.pump()
    assert app.queue == []           # task dropped, not queued forever
    assert any("did not finish loading within" in m for m in app.logs)
    assert after.pending == []       # gave up — no reschedule


def test_enqueue_keeps_waiting_past_soft_deadline_while_worker_loads(monkeypatch):
    # Real case: large-v3 on CPU needed ~125 s; the task was dropped at 120 s.
    from app.services.transcription_service import HEADLESS_READY_TIMEOUT_S

    clock = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])
    svc = _FakeService(ready=False, active=False)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    clock["t"] = 1000.0 + HEADLESS_READY_TIMEOUT_S + 5   # past the soft deadline
    after.pump()
    assert app.queue == []
    assert len(after.pending) == 1                      # still polling
    assert not any("timed out" in m for m in app.logs)
    svc._ready = True                                    # "Model loaded"
    after.pump()
    assert len(app.queue) == 1


def test_enqueue_gives_up_at_once_when_the_worker_died_while_loading(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])
    svc = _FakeService(ready=False, active=False)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    _call(app)
    svc._active = False                                  # load failed, worker gone
    clock["t"] = 1000.0 + 3                              # seconds, not the long cap
    after.pump()
    assert app.queue == []
    # Said as what it is: the engine stopped, not a slow load.
    assert any("engine stopped while loading" in m for m in app.logs)
    assert not any("timed out" in m or "within" in m for m in app.logs)
    assert after.pending == []


def _waiting_task(path: str) -> object:
    from core.task import TranscriptionTask

    task = TranscriptionTask(path)
    task.status = "waiting"
    return task


def test_enqueue_skips_a_file_already_queued_by_hand():
    """The same file queued by hand is not transcribed a second time.

    The model load can take minutes between the download finishing and the
    real enqueue; the user can queue the downloaded file by hand in that
    window (or an earlier copy of it may still be waiting). Without the
    duplicate guard the auto-transcribe enqueue ran the same file twice in
    parallel, both runs writing the same output files.
    """
    svc = _FakeService(ready=True)  # worker ready: _enqueue runs at once
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    app.queue.append(_waiting_task("/tmp/clip.mp4"))
    _call(app)
    assert len(app.queue) == 1      # only the hand-queued job, no duplicate
    assert any("already in the queue" in m for m in app.logs)
    assert after.pending == []      # nothing left polling


def test_enqueue_dup_release_download_row():
    """A duplicate skip hands the waiting download row back instead of
    leaving it mirrored to a transcription that will never run."""
    svc = _FakeService(ready=True)
    after = _FakeAfter()
    app = _FakeApp(svc, after)
    app.queue.append(_waiting_task("/tmp/clip.mp4"))
    row = SimpleNamespace(
        status="finished", end_time=1.0, transcription_task=None,
        make_subbed_video=False,
    )
    App.enqueue_transcription_from_download(app, "/tmp/clip.mp4", "en", source_download=row)  # type: ignore[arg-type]
    assert len(app.queue) == 1
    assert row.transcription_task is None
    assert row.status == "finished"
    assert row.end_time == 1.0      # untouched: the row had already ended


@pytest.mark.parametrize("make_subbed_video", [False, True])
def test_finished_download_releases_a_duplicate_with_a_ready_worker(tmp_path, make_subbed_video):
    from app.domain.tasks import VideoDownloadTask
    from app.services.download_service import DownloadService

    media = tmp_path / "clip.mp4"
    media.write_bytes(b"saved")
    app = _FakeApp(_FakeService(ready=True), _FakeAfter())
    app.queue.append(_waiting_task(str(media)))
    app.app_config = {"auto_transcribe_after_download": True}
    app.download_queue = []
    app.download_current = None
    history = []
    app.history = SimpleNamespace(finish_download=lambda *a, **kwargs: history.append(kwargs) or True)
    app.refresh_download_queue = lambda: None
    app.enqueue_transcription_from_download = App.enqueue_transcription_from_download.__get__(app)
    service = app.download_service = DownloadService(app)
    service._subbed_without_video = lambda *_: ""
    task = VideoDownloadTask("https://example.com/c", str(tmp_path), "Audio and video -> mp4", {})
    task.status = "running"
    task.history_id = 1
    task.make_subbed_video = make_subbed_video

    service._finish(task, "finished", str(media))

    assert len(app.queue) == 1
    assert task.transcription_task is None
    assert task.end_time is not None
    assert media.read_bytes() == b"saved"
    assert not any("Now transcribing" in message for message in app.logs)
    assert len(history) == 1
    assert history[0]["output_paths"] == [str(media)]
    if make_subbed_video:
        assert task.status == history[0]["status"] == "error"
        assert "already queued" in history[0]["error"]
        assert not any("Downloaded" in message for message in app.logs)
    else:
        assert task.status == history[0]["status"] == "finished"
        assert any("Downloaded" in message for message in app.logs)
