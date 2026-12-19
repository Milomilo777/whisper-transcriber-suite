"""Slice b23 bug-hunt tests for the server job manager (jobs.py).

Each test pins one defect found by reading the settle/reclaim path; all run
against a stubbed transcribe callable (never the real model, no network).
"""
from __future__ import annotations

import os
import time
from typing import Any

import pytest

from core.server.jobs import (
    STATUS_ERROR,
    STATUS_FINISHED,
    JobManager,
)

from tests.timing import HANG_TIMEOUT


def _wait_terminal(mgr: JobManager, job_id: str, timeout: float = HANG_TIMEOUT) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = mgr.get(job_id)
        if job is not None and job.status in (
            STATUS_FINISHED, STATUS_ERROR, "cancelled",
        ):
            return job
        time.sleep(0.02)
    return mgr.get(job_id)


def _make_manager(tmp_path, transcribe_fn, **kw) -> JobManager:
    mgr = JobManager(
        transcribe_fn,
        jobs_root=str(tmp_path / "server_jobs"),
        outputs_root=str(tmp_path / "server_outputs"),
        record_history=False,
        **kw,
    )
    mgr.start()
    return mgr


# --- item 1: the settings file must not defeat the retained-folder proof -----

def test_failed_job_with_settings_folder_is_reclaimed(tmp_path, monkeypatch):
    """A failed job's folder must not be retained by the server's own settings.

    The engine raised before writing anything, so the job folder ends up
    holding only server-owned files: the marker, the empty keep guard and the
    per-job settings file (.whisperproject.json, written because the job
    carried options). None of them is a result, so the uncertainty proof in
    _only_retained_files must pass and _drain must reclaim the folder. It
    used to keep the folder for ever (and, after eviction, as an orphan no
    purge ever touches), because the settings file was not accounted.
    """
    def boom(task, progress_cb=None, log_cb=None, language_cb=None):
        raise RuntimeError("engine exploded")

    mgr = _make_manager(tmp_path, boom)
    settings_seen = {}

    original_settle = mgr._settle

    def spying_settle(job, status, db, rid, duration, language,
                      error="", *, guard_created=False):
        # The folder can be reclaimed the moment the job reads as terminal,
        # so check the settings file here, while the folder still exists.
        settings_seen["present"] = os.path.isfile(
            os.path.join(job.work_dir, ".whisperproject.json"))
        return original_settle(job, status, db, rid, duration, language,
                               error=error, guard_created=guard_created)

    monkeypatch.setattr(mgr, "_settle", spying_settle)
    try:
        jid = mgr.submit_upload("clip.mp4", b"data", ["txt"],
                                options={"diarization_enabled": True})
        job = _wait_terminal(mgr, jid)
        assert job is not None and job.status == STATUS_ERROR
        assert settings_seen == {"present": True}
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and os.path.isdir(job.work_dir):
            time.sleep(0.02)
        assert not os.path.isdir(job.work_dir), (
            "job folder holding only server-owned files was never reclaimed")
    finally:
        mgr.stop()


def test_failed_job_folder_with_an_unknown_file_is_still_retained(tmp_path):
    """Genuinely unaccounted files still keep the folder (fail-closed intact)."""
    def writes_unknown_then_raises(task, progress_cb=None, log_cb=None,
                                   language_cb=None):
        base, _ = os.path.splitext(task.file_path)
        with open(base + ".mystery.bin", "wb") as f:
            f.write(b"unknown engine artifact")
        raise RuntimeError("engine exploded after writing")

    mgr = _make_manager(tmp_path, writes_unknown_then_raises)
    try:
        jid = mgr.submit_upload("clip.mp4", b"data", ["txt"],
                                options={"diarization_enabled": True})
        job = _wait_terminal(mgr, jid)
        assert job is not None and job.status == STATUS_ERROR
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline and not os.path.isfile(
                os.path.join(job.work_dir, "clip.mystery.bin")):
            time.sleep(0.02)
        # Give the worker's post-run reclaim a chance to run.
        time.sleep(0.3)
        assert os.path.isdir(job.work_dir), (
            "an unaccounted engine artifact must retain the folder")
    finally:
        mgr.stop()


# --- item 2: pause/resume must be refused while a job is settling ------------

def test_pause_and_resume_are_refused_while_a_job_is_settling(tmp_path, monkeypatch):
    """pause()/resume() must not flip a job that is already settling.

    cancel() refuses once settling (the client must not see "cancelled" for a
    finished job); pause()/resume() only checked terminal status, so a flip in
    the settle window answered 200 OK and left job.paused set for ever — the
    finished job then reported "paused": true in every poll.
    """
    observed: dict[str, bool] = {}

    def writing(task, progress_cb=None, log_cb=None, language_cb=None):
        base, _ = os.path.splitext(task.file_path)
        with open(base + ".txt", "w", encoding="utf-8") as f:
            f.write("transcript")
        task.output_paths = [base + ".txt"]

    mgr = _make_manager(tmp_path, writing)
    original_settle = mgr._settle

    def spying_settle(job, status, db, rid, duration, language,
                      error="", *, guard_created=False):
        observed["pause"] = mgr.pause(job.job_id)
        observed["resume"] = mgr.resume(job.job_id)
        observed["cancel"] = mgr.cancel(job.job_id)
        return original_settle(job, status, db, rid, duration, language,
                               error=error, guard_created=guard_created)

    monkeypatch.setattr(mgr, "_settle", spying_settle)
    try:
        jid = mgr.submit_upload("clip.mp4", b"data", ["txt"])
        job = _wait_terminal(mgr, jid)
        assert job is not None and job.status == STATUS_FINISHED
        assert observed == {"pause": False, "resume": False, "cancel": False}
        assert job.paused is False
    finally:
        mgr.stop()
