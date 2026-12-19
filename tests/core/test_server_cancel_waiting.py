"""A cancelled waiting job must release capacity while the worker is busy."""

from pathlib import Path
from threading import Event

import pytest

from core.server.jobs import JobManager, QueueFull

from tests.timing import HANG_TIMEOUT


def test_cancel_waiting_job_releases_slot_before_first_job_finishes(tmp_path):
    started, release = Event(), Event()

    def wait(task, *_):
        started.set()
        release.wait(HANG_TIMEOUT)

    manager = JobManager(wait, max_queued=1, jobs_root=str(tmp_path / "jobs"),
                         record_history=False)
    manager.start()
    try:
        running = manager.submit_upload("long.wav", b"long", ["txt"])
        assert started.wait(HANG_TIMEOUT)
        assert manager.pause(running)
        old = manager.submit_upload("wrong.wav", b"wrong", ["txt"])
        with pytest.raises(QueueFull):
            manager.submit_upload("other.wav", b"other", ["txt"])
        assert manager.cancel(old)
        cancelled = manager.get(old)
        assert cancelled.status == "cancelled"
        assert not Path(cancelled.work_dir).exists()
        assert old not in manager._queue
        replacement = manager.submit_upload("right.wav", b"right", ["txt"])
        assert manager.get(replacement).status == "queued"
        assert manager.queue_counts()["queued"] == 1
    finally:
        release.set()
        manager.stop()
