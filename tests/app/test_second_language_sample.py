"""The second language must keep the same recording across a model load."""
import os
import wave
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as ds
from core.media_audio import recording_digest
from core.task import source_unchanged
from tests.app.test_download_reuse import saved  # noqa: F401
from tests.app.test_download_second_request import first, _choose  # noqa: F401
from tests.core.test_enqueue_after_download_async import _FakeAfter, _FakeService


@pytest.mark.parametrize("case", ["changed", "same", "wrong_path", "wrong_stamp"])
def test_dependent_download_keeps_transfer_sample(first, monkeypatch, case):
    svc, row, old = first
    path = old.with_suffix(".wav")

    def write(sample):
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(sample.to_bytes(2, "little") * 16000)

    write(100)
    key = ds.download_guard.norm(str(path))
    stamp = ds._media_stamp(str(path))
    row.completed_media = {key: stamp}
    evidence = (key, tuple(stamp), recording_digest(path))
    if case == "wrong_path":
        evidence = str(old), evidence[1], evidence[2]
    if case == "wrong_stamp":
        evidence = key, (0, 0, 0, 0), evidence[2]
    row.completed_sample = evidence
    # A waiting file is sampled in a thread; here only what the download brings along counts.
    monkeypatch.setattr("core.media_audio.start_recording_samples", lambda tasks: None)
    _choose(monkeypatch, svc, "fa")
    svc.enqueue_from_form()
    app = svc.app
    second = app.download_queue[1]
    svc._finish(row, "finished", str(path))
    row.status = "finished"
    app.download_service = svc
    app.transcription_service = workers = _FakeService()
    app.after = _FakeAfter()
    app._when_worker_ready = App._when_worker_ready.__get__(app)
    app.enqueue_transcription_from_download = App.enqueue_transcription_from_download.__get__(app)
    app.refresh = app._warn_english_only = Mock()
    app.queue = []
    svc.process_queue()
    assert not app.queue and second.status == "transcribing"
    if case == "changed":
        original = path.stat()
        write(900)
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 2_000_000_000))
        assert path.stat().st_size == original.st_size
    workers._ready = True
    app.after.pump()
    if case.startswith("wrong"):
        assert second.completed_sample is None
        assert not app.queue[0].source_digest
    else:
        assert second.completed_sample == evidence
        task, = app.queue
        assert task.source_digest == evidence[2]
        assert source_unchanged(task) == (case == "same")


@pytest.mark.parametrize("case", ["same", "alias", "unrelated", "wrong_path", "wrong_stamp", "legacy"])
def test_restart_preserves_transfer_and_video_identity(saved, case):
    svc, row, path = saved
    app = svc.app
    key = ds.download_guard.norm(str(path))
    stamp = row.completed_media[key]
    row.video_key = ("Youtube", "123456789ab")
    evidence = key, tuple(stamp), recording_digest(path)
    if case == "wrong_path":
        evidence = key + ".other", tuple(stamp), evidence[2]
    if case == "wrong_stamp":
        evidence = key, (0, 0, 0, 0), evidence[2]
    if case != "legacy":
        row.completed_sample = evidence
    svc._finish_history(row, "finished", [str(path)])
    record, = app.history.matching_downloads(row.url)
    restored = svc._saved_row(record)
    assert restored.video_key == row.video_key
    expected = evidence if case in ("same", "alias", "unrelated") else None
    assert restored.completed_sample == expected
    app.download_queue.clear()
    app.auto_transcribe_var.set(True)
    if case in ("alias", "unrelated"):
        app.download_url_var.set("https://example.org/alternate")
        app.current_video_key_url = app.download_url_var.get()
        app.current_video_key = row.video_key if case == "alias" else ("Youtube", "other")
    svc.enqueue_from_form()
    if case == "unrelated":
        svc._ask_saved.assert_not_called()
        return
    svc._ask_saved.assert_called_once()
    pending, = app.history.pending_downloads()
    after = svc._saved_row(pending)
    assert after.video_key == row.video_key
    assert after.completed_sample == expected
