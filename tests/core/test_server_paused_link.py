"""A link paused in the queue must not start downloading until resumed."""

from pathlib import Path
from threading import Event

from core.server import jobs

from tests.timing import HANG_TIMEOUT


def test_paused_link_waits_before_downloading(tmp_path, monkeypatch):
    checked, called = Event(), Event()
    paused_at_download = []

    class ObservedJob(jobs.Job):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            if name == "paused" and value:
                checked.set()
            return value

    def download(url, directory, limits):
        paused_at_download.append(manager.get(jid).paused)
        called.set()
        path = Path(directory) / "clip.wav"
        path.write_bytes(b"audio")
        return str(path)

    monkeypatch.setattr(jobs, "Job", ObservedJob)
    monkeypatch.setattr(jobs.offline, "require_online", lambda *_: None)
    manager = jobs.JobManager(lambda *_: None, download_fn=download,
                              jobs_root=str(tmp_path / "jobs"), record_history=False)
    # Enter the queue after URL validation, without any host lookup.
    with manager._lock:
        job = manager._new_job("url", ["txt"], "", "https://example.org/clip")
        jid = job.job_id
        manager._queue.append(jid)
    assert manager.pause(jid)
    checked.clear()
    manager.start()
    try:
        # Wait until dispatch (or the download itself) actually observes the pause.
        assert checked.wait(HANG_TIMEOUT)
        assert manager.get(jid).status == "queued"
        assert manager.resume(jid)
        assert called.wait(HANG_TIMEOUT)
        assert paused_at_download == [False]
    finally:
        manager.stop()
