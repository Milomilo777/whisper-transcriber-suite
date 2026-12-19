"""Server jobs say when they run on the CPU because the GPU could not be used.

``GET /api/jobs/<id>`` and the MCP ``job_status`` tool return ``Job.public_dict()``. An AI assistant
polling a job must be able to read "running on the CPU because <reason>, expect it to be much
slower" while the job runs, not find out hours later. Hermetic: the engine is faked.
"""
from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace
from typing import Any

import pytest

import core.server as server_pkg
from core import transcriber as tr
from core.server import jobs as jobs_mod
from core.server.jobs import STATUS_FINISHED, JobManager
from tests.core.test_server_jobs import _make_manager, _wait_terminal

from tests.timing import HANG_TIMEOUT

CUBLAS = "Library cublas64_12.dll is not found or cannot be loaded"


def _eff(device="cpu", requested="cuda", downgraded=True, reason=CUBLAS):
    return tr.EffectiveDevice(device=device, compute_type="int8", requested_device=requested,
                              downgraded=downgraded, fallback_reason=reason)


def _job() -> jobs_mod.Job:
    return jobs_mod.Job(job_id="j1", kind="upload", formats=["srt"])


# --- the job model -----------------------------------------------------------------------------

def test_a_job_without_warnings_keeps_its_exact_public_shape():
    assert "warnings" not in _job().public_dict()


def test_public_dict_lists_the_warnings():
    job = _job()
    job.add_warning("Running on the CPU: slow.")
    job.add_warning("Second note.")
    assert job.public_dict()["warnings"] == ["Running on the CPU: slow.", "Second note."]


def test_a_repeated_warning_is_kept_once():
    job = _job()
    for _ in range(3):
        job.add_warning("Same.")
    assert job.warnings == ["Same."]


def test_warnings_are_bounded_and_blank_ones_ignored():
    job = _job()
    job.add_warning("")
    job.add_warning("   ")
    job.add_warning("x" * 5000)
    for n in range(50):
        job.add_warning(f"note {n}")
    assert len(job.warnings) <= jobs_mod.MAX_JOB_WARNINGS
    assert all(0 < len(w) <= jobs_mod.MAX_JOB_WARNING_CHARS for w in job.warnings)


def test_public_warnings_show_no_local_paths():
    job = _job()
    job.add_warning("The GPU library failed: [Errno 2] No such file: 'C:\\Users\\Owner\\AppData\\x\\cublas.dll'")
    shown = job.public_dict()["warnings"][0]
    assert "Owner" not in shown and "AppData" not in shown and "cublas.dll" in shown


def test_the_single_warning_field_is_unchanged():
    job = _job()
    job.warning = "Results retained by the server; saving beside the original failed."
    job.add_warning("Running on the CPU.")
    shown = job.public_dict()
    assert shown["warning"] == job.warning and shown["warnings"] == ["Running on the CPU."]


def test_the_server_task_hands_warnings_to_its_job():
    job = _job()
    jobs_mod._ServerTask(job).add_warning("Hello.")
    assert job.warnings == ["Hello."]


# --- the real adapter --------------------------------------------------------------------------

def _run_adapter(monkeypatch, steps: list[Any]) -> jobs_mod.Job:
    """Run ``_real_transcribe`` on a job; ``steps`` are device states, one per progress call."""
    job = _job()
    task = jobs_mod._ServerTask(job)
    state = {"eff": steps[0]}
    monkeypatch.setattr(tr, "get_effective_device", lambda *a: state["eff"])
    monkeypatch.setattr(tr, "release_language_model", lambda: None)
    seen: list[int] = []

    def fake_transcribe(_task, progress_cb=None, log_cb=None, language_cb=None):
        for n, eff in enumerate(steps):
            state["eff"] = eff
            progress_cb(10 * (n + 1))

    monkeypatch.setattr(tr, "transcribe", fake_transcribe)
    server_pkg._real_transcribe(task, seen.append, None, None)
    assert seen == [10 * (n + 1) for n in range(len(steps))]  # the caller's progress still arrives
    return job


def test_the_adapter_warns_once_when_the_engine_fell_back_to_the_cpu(monkeypatch):
    job = _run_adapter(monkeypatch, [_eff(), _eff(), _eff()])
    assert len(job.warnings) == 1
    assert "CPU" in job.warnings[0] and "slower" in job.warnings[0] and "cublas64_12.dll" in job.warnings[0]


def test_the_adapter_notices_a_fallback_that_starts_mid_job(monkeypatch):
    gpu = _eff(device="cuda", downgraded=False, reason="")
    job = _run_adapter(monkeypatch, [gpu, gpu, _eff(reason="CUDA decoding failed during transcription")])
    assert len(job.warnings) == 1 and "CUDA decoding failed" in job.warnings[0]


@pytest.mark.parametrize("eff", [
    _eff(device="cuda", downgraded=False, reason=""),
    _eff(device="cpu", requested="cpu", downgraded=False, reason=""),
])
def test_the_adapter_says_nothing_on_a_gpu_or_a_requested_cpu_run(monkeypatch, eff):
    assert _run_adapter(monkeypatch, [eff, eff]).warnings == []


def test_a_task_without_the_hook_and_a_failing_probe_still_transcribe(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(tr, "release_language_model", lambda: None)
    monkeypatch.setattr(tr, "transcribe", lambda task, p=None, *a: (p(5), calls.append("ran")))
    monkeypatch.setattr(tr, "get_effective_device", lambda *a: _eff())
    server_pkg._real_transcribe(SimpleNamespace(language_model="", route_warning=""), lambda p: None)  # no add_warning

    def boom(*a: Any):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(tr, "get_effective_device", boom)
    job = _job()
    server_pkg._real_transcribe(jobs_mod._ServerTask(job), lambda p: None)
    assert calls == ["ran", "ran"] and job.warnings == []


def test_a_language_model_job_is_not_judged_by_the_whisper_device(monkeypatch):
    monkeypatch.setattr(tr, "get_effective_device", lambda *a: _eff())
    monkeypatch.setattr(tr, "transcribe_with_language_model",
                        lambda mid, task, progress_cb=None, *a: progress_cb and progress_cb(5))
    monkeypatch.setattr(tr, "transcribe", lambda *a: pytest.fail("the language model ran"))
    job = _job()
    task = jobs_mod._ServerTask(job)
    task.language_model = "some/model"
    server_pkg._real_transcribe(task, lambda p: None)
    assert job.warnings == []


# --- through the manager, the way a client sees it ---------------------------------------------

def test_a_polling_client_reads_the_warning_while_the_job_runs_and_after(tmp_path, monkeypatch):
    monkeypatch.setattr(tr, "get_effective_device", lambda *a: _eff())
    monkeypatch.setattr(tr, "release_language_model", lambda: None)
    reached = threading.Event()
    release = threading.Event()

    def fake_transcribe(task, progress_cb=None, log_cb=None, language_cb=None):
        progress_cb(10)
        reached.set()
        assert release.wait(HANG_TIMEOUT)
        base, _ = os.path.splitext(task.file_path)
        with open(f"{base}.srt", "w", encoding="utf-8") as f:
            f.write("1\n")
        progress_cb(100)

    monkeypatch.setattr(tr, "transcribe", fake_transcribe)
    mgr = _make_manager(tmp_path, server_pkg._real_transcribe)
    try:
        job_id = mgr.submit_upload("a.wav", b"RIFF", ["srt"])
        assert reached.wait(HANG_TIMEOUT)
        running = mgr.get(job_id).public_dict()
        assert running["status"] == "running"
        assert len(running["warnings"]) == 1 and "slower" in running["warnings"][0]
        release.set()
        job = _wait_terminal(mgr, job_id)
        assert job.status == STATUS_FINISHED
        done = job.public_dict()
        assert done["warnings"] == running["warnings"]
        assert json.loads(json.dumps(done))["warnings"] == running["warnings"]  # plain JSON
    finally:
        release.set()
        mgr.stop()


def test_the_mcp_job_status_tool_carries_the_warnings():
    from core.server import mcp

    job = _job()
    job.add_warning("Running on the CPU because the GPU could not be used.")

    class _Manager:
        def get(self, job_id):
            return job if job_id == "j1" else None

    result = mcp._job_status({"job_id": "j1"}, _Manager())
    assert result["structuredContent"]["warnings"] == job.warnings
    assert json.loads(result["content"][0]["text"])["warnings"] == job.warnings


def test_the_web_page_shows_the_warnings_list():
    from pathlib import Path

    from core.server import httpd

    page = (Path(httpd._STATIC_DIR) / "index.html").read_text(encoding="utf-8")
    assert "j.warnings" in page


def test_a_long_warning_repeated_on_every_tick_is_kept_once():
    job = _job()
    long_text = "GPU unavailable " + "x" * (jobs_mod.MAX_JOB_WARNING_CHARS + 50)
    for _ in range(3):
        job.add_warning(long_text)
    assert len(job.warnings) == 1
    assert len(job.warnings[0]) <= jobs_mod.MAX_JOB_WARNING_CHARS
