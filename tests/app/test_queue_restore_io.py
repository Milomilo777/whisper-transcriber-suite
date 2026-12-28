"""Startup recovery reads the recording, its checkpoint and Live marks off Tk."""
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from app.services.transcription_service import SmallerModelRetryPlan, prepare_smaller_model_retry_task
from core import _checkpoint, live_sidecar, media_audio
from core.history import HistoryDB
from core.task import TranscriptionTask, task_run_options


@pytest.mark.parametrize("marked", [False, True])
def test_smaller_retry_never_round_trips_live_sidecars(tmp_path, monkeypatch, marked):
    source = tmp_path / "คุย.wav"
    source.touch()
    task = TranscriptionTask(str(source))
    task.source_identity = media_audio.repair_identity(source)
    task.live_marks = [.8] if marked else []
    read, write = Mock(return_value=[]), Mock()
    monkeypatch.setattr(live_sidecar, "save_marks", write)
    monkeypatch.setattr(live_sidecar, "load_marks", read)
    retry = prepare_smaller_model_retry_task(task, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    assert retry.source_identity == task.source_identity
    assert retry.live_marks == task.live_marks and retry.live_marks is not task.live_marks
    read.assert_not_called()
    write.assert_not_called()


@pytest.mark.parametrize("mode", ["waiting", "accept", "decline", "overlap"])
def test_restore_reads_files_on_input_thread(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(live_sidecar, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_checkpoint, "user_data_dir", lambda: tmp_path)
    owner = threading.get_ident()
    main_reads = []

    def observe(module, name):
        original = getattr(module, name)

        def run(*args, **kwargs):
            if threading.get_ident() == owner:
                main_reads.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, name, run)

    with HistoryDB(tmp_path / "history.db") as db:
        jobs = []
        for stem in ["گفت‌وگو", "عربي", "录音"]:
            source = tmp_path / f"{stem}.wav"
            source.touch()
            task = TranscriptionTask(str(source))
            task.source_identity = media_audio.repair_identity(source)
            jobs.append(task)
        jobs[1].live_marks = [.07]
        db.record_waiting_batch(
            [(t.file_path, "", "transcribe", task_run_options(t, dispatched=True)) for t in jobs],
            waiting_model="small" if mode == "waiting" else "",
        )
        db.mark_interrupted()
        alias = tmp_path / "another.wav"
        alias.hardlink_to(jobs[0].file_path)
        for method in ("model_waits", "list_interrupted_transcriptions", "claim_instance_lock",
                       "dismiss_interrupted_transcriptions"):
            observe(db, method)
        observe(live_sidecar, "load_marks")
        observe(_checkpoint, "checkpoint_offer_token")
        observe(_checkpoint, "has_checkpoint")
        observe(ui, "_resume_source_id")
        observe(ui, "_resume_source_name")

        def on_ui(*args, **kwargs):
            assert threading.get_ident() == owner
            return mode != "decline"

        monkeypatch.setattr(ui.messagebox, "askyesno", on_ui)
        callbacks = []
        app = SimpleNamespace(history=db, queue=[], _history_owner=True, log=on_ui, refresh=on_ui,
                              nb=Mock(), t2=object(), _when_worker_ready=lambda cb, **kw: cb(),
                              _run_input_check=lambda work, done: callbacks.append((work, done)))
        (ui.App._restore_model_waits if mode == "waiting" else ui.App._maybe_offer_crash_resume)(app)
        assert not app.queue and callbacks
        with ThreadPoolExecutor(max_workers=1) as pool:
            while callbacks:
                work, done = callbacks.pop(0)
                result = pool.submit(work).result(timeout=10)
                if mode == "overlap" and app.__dict__.get("_accepted_crash_resume") and not app.queue:
                    app.queue.append(TranscriptionTask(str(alias)))
                done(result)
        assert not main_reads
        if mode == "decline":
            assert not app.queue and not db.list_interrupted_transcriptions()
        else:
            assert len(app.queue) == 3
            assert app.queue[0].file_path == (str(alias) if mode == "overlap" else jobs[0].file_path)
            assert app.queue[1].live_marks == [.07] and not app.queue[2].live_marks
            assert app.queue[1].folder_source_key

@pytest.mark.parametrize("arrived", ["same", "translate", "finished"])
def test_model_wait_rechecks_a_batch_which_arrived_during_restore(tmp_path, arrived):
    from app.services.folder_scan import source_key

    media, alias = tmp_path / "درس‌ها.wav", tmp_path / "音.wav"
    media.touch()
    alias.hardlink_to(media)
    with HistoryDB(tmp_path / "history.db") as db:
        db.record_waiting_batch([(str(media), "", "transcribe", {})], waiting_model="small")
        pending = []
        app = SimpleNamespace(queue=[], history=db, refresh=Mock(), nb=Mock(), t2=object(),
                              _run_input_check=lambda work, done: pending.append((work(), done)))
        ui.App._restore_model_waits(app)
        incoming = TranscriptionTask(str(alias))
        incoming.folder_source_key = source_key(str(alias))
        if arrived == "translate":
            incoming.whisper_task = "translate"
        if arrived == "finished":
            incoming.status = "finished"
        app.queue.append(incoming)
        result, done = pending.pop()
        done(result)
        assert len(app.queue) == (1 if arrived == "same" else 2)
        assert db.model_waits()


@pytest.mark.parametrize("changed", [True, False])
def test_restore_checks_download_on_worker_and_uses_only_unchanged_path(tmp_path, monkeypatch, changed):
    media = tmp_path / "گفت‌وگو.wav"
    media.touch()
    job = TranscriptionTask(str(media))
    job.download_id = 100
    row = SimpleNamespace(history_id=100, status="finished", transcript_error="paused",
                          saved_path=str(media), transcription_task=None)
    owner = threading.get_ident()
    checked = []

    def same(a, b):
        checked.append(threading.get_ident())
        return a == b

    monkeypatch.setattr(ui, "_same_file", same)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *args, **kwargs: True)
    with HistoryDB(tmp_path / "history.db") as db, ThreadPoolExecutor(max_workers=1) as pool:
        db.record_waiting_batch([(str(media), "", "transcribe", task_run_options(job, dispatched=True))])
        db.mark_interrupted()
        pending = []
        app = SimpleNamespace(queue=[], history=db, refresh=Mock(), log=Mock(), download_queue=[row],
                              _launch_download_ids=set(), download_service=Mock(), refresh_download_queue=Mock(),
                              _when_worker_ready=lambda cb, **kw: cb(),
                              _run_input_check=lambda work, done: pending.append((work, done)))
        ui.App._maybe_offer_crash_resume(app)
        while pending:
            work, done = pending.pop(0)
            result = pool.submit(work).result(timeout=10)
            if checked and changed:
                row.saved_path = str(tmp_path / "other.wav")
            done(result)
        assert len(checked) == 1 and checked[0] != owner
        assert row.transcription_task is (None if changed else app.queue[0])
        app.download_service.recovery_candidates.assert_not_called()


@pytest.mark.parametrize("change", ["model", "folder", "late", "same", "catalog"])
def test_restore_retains_approved_loader(tmp_path, monkeypatch, change):
    source = tmp_path / "درس‌اول ไทย.wav"
    source.touch()
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "loader.db") as db:
        db.record_waiting_batch([(str(source), "", "transcribe", {})])
        db.mark_interrupted()
        checks = []
        app = SimpleNamespace(queue=[], app_config={"whisper_model": "small"}, history=db,
                              log=Mock(), refresh=Mock(), _when_worker_ready=lambda cb, **kw: cb(),
                              _run_input_check=lambda work, done: checks.append((work, done)))
        if change == "catalog":
            app.app_config["model"] = {"name": "small"}
        ui.App._maybe_offer_crash_resume(app)
        while checks:
            work, done = checks.pop(0)
            result = work()
            if getattr(app, "_accepted_crash_resume", False):
                if change == "late" and not app.queue:
                    app.queue.append(TranscriptionTask(str(tmp_path / "中文.wav")))
                elif change == "folder":
                    app.app_config["model_path"] = str(tmp_path / "other")
                elif change != "same":
                    app.app_config["whisper_model"] = "large"
            done(result)
        assert bool([t for t in app.queue if t.file_path == str(source)]) == (change == "same")
        if change != "same":
            assert not app._accepted_crash_resume and db.list_interrupted_transcriptions()
