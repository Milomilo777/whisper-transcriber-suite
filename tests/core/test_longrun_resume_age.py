"""A previously accepted resume must survive the startup cleanup while the model loads."""
import os
import threading
import time
from types import SimpleNamespace

import pytest

from app import app as ui
from core import _checkpoint as cp
from core.history import HistoryDB


@pytest.mark.parametrize("status", ["error", "interrupted"])
def test_startup_sweep_preserves_an_accepted_resume(tmp_path, monkeypatch, status):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    media = tmp_path / "lecture.wav"
    media.write_bytes(b"source")
    receipt = "a" * 32
    old = time.time() - 15 * 86400
    saved = cp.write_checkpoint(
        str(media), backend="faster_whisper", model_name="small", language="en",
        language_probability=0.99, cfg_fingerprint="test", last_end_time=1.0,
        segments=[{"start": 0.0, "end": 1.0, "text": "only surviving copy"}],
        checkpoint_time=old, resume_id=receipt, owner_run_id="b" * 16,
        transcription_completed=True,
    )
    os.utime(saved, (old, old))
    assert cp.has_resume_checkpoint(str(media), receipt)
    data = cp.load_checkpoint(str(media))
    assert data and not cp.validate_checkpoint(
        data, backend="faster_whisper", model_name="small", cfg_fingerprint="test",
    )
    before = saved.read_bytes()
    ready = []
    logs = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)

    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_transcription(str(media), started_at=int(old), model="small")
        if status == "error":
            db.finish_transcription(row, "error", run_options={"resume_checkpoint_id": receipt})
        else:
            db.mark_interrupted()
        app = SimpleNamespace(
            history=db, queue=[], log=logs.append, refresh=lambda: None,
            _when_worker_ready=lambda callback, **kwargs: ready.append(callback),
        )
        # Startup offers the job at 700 ms. The unrelated 1500 ms cleanup
        # can finish before the worker becomes ready. No Tk loop required.
        ui.App._maybe_offer_crash_resume(app)
        assert len(ready) == 1
        start = threading.Thread.start

        def run_cleanup(thread):
            if thread.name == "partials-sweep":
                thread.run()
            else:
                start(thread)

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", run_cleanup)
            ui.App._sweep_partials_at_startup(app)
        ready[0]()
        assert len(app.queue) == 1 and app.queue[0].resume, (logs, saved.exists())
        assert saved.read_bytes() == before
        if status == "error":
            assert app.queue[0].resume_from_checkpoint == receipt


@pytest.mark.parametrize("old_checkpoint", [True, False])
def test_repair_stays_until_its_last_checkpoint_is_released(tmp_path, monkeypatch, old_checkpoint):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    monkeypatch.setattr("core._proc.pid_may_be_alive", lambda pid: False)
    repair = cp.partials_dir() / "repaired-audio-1-abcdefgh.wav"
    repair.write_bytes(b"needed")
    os.utime(repair, (1, 1))
    source = tmp_path / "talk.wav"
    source.touch()
    saved = cp.write_checkpoint(
        str(source), backend="faster_whisper", model_name="small", language="en",
        language_probability=0.9, cfg_fingerprint="test", last_end_time=2.0,
        segments=[{"start": 0, "end": 2, "text": "long" * 30000}],
        checkpoint_time=1, repair_name=repair.name,
    )
    if old_checkpoint:
        os.utime(saved, (1, 1))
    assert cp.sweep_partials() == 0
    assert saved.is_file() and repair.read_bytes() == b"needed"
    cp.delete_checkpoint(str(source))
    assert cp.sweep_partials() == 1
    assert not repair.exists()


def test_sweep_during_publication_keeps_the_repair(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    monkeypatch.setattr(cp, "_REPLACE_RETRY_SECONDS", 0)
    monkeypatch.setattr("core._proc.pid_may_be_alive", lambda pid: False)
    repair = cp.partials_dir() / "repaired-audio-1-abcdefgh.wav"
    repair.write_bytes(b"needed")
    os.utime(repair, (1, 1))
    replace = os.replace

    def sweep_before_publish(src, dest):
        assert cp.sweep_partials() == 0
        replace(src, dest)

    monkeypatch.setattr(os, "replace", sweep_before_publish)
    source = tmp_path / "talk.wav"
    source.touch()
    cp.write_checkpoint(
        str(source), backend="faster_whisper", model_name="small", language="en",
        language_probability=0.9, cfg_fingerprint="test", last_end_time=2.0,
        segments=[{"start": 0, "end": 2, "text": "progress"}],
        checkpoint_time=1, repair_name=repair.name,
    )
    assert repair.read_bytes() == b"needed"
