"""A GPU request that ended on the CPU must be said out loud, not only in ``downgraded``.

Incident: a job asked for CUDA, the cuBLAS library was missing, the engine fell back to the CPU and
a 104-minute file ran for hours at 0.46x real time. A headless caller (the worker's stdout protocol,
the HTTP/MCP server jobs) only had ``"downgraded": true`` in ``ready``. These tests pin the explicit
``warning`` event (once per downgrade, never on a normal GPU or a requested-CPU run), the shared
payload builder and what the desktop parent does with the event. Hermetic: nothing loads a model.
"""
from __future__ import annotations

import io
import json
import sys
from typing import Any

import pytest

from core import transcriber as tr
from core import worker

CUBLAS = ("Library cublas64_12.dll is not found or cannot be loaded This usually means the NVIDIA "
          "cuBLAS runtime library is missing or broken. Advanced > Re-detect hardware can install it.")


def _eff(device="cpu", requested="cuda", downgraded=True, reason=CUBLAS, compute="int8"):
    return tr.EffectiveDevice(device=device, compute_type=compute, requested_device=requested,
                              downgraded=downgraded, fallback_reason=reason)


# --- the shared payload ------------------------------------------------------------------------

def test_payload_for_a_gpu_request_that_ended_on_the_cpu():
    found = tr.gpu_fallback_warning(_eff())
    assert found is not None
    assert found["code"] == "gpu_fallback_cpu"
    assert found["requested_device"] == "cuda" and found["device"] == "cpu"
    assert found["reason"] == CUBLAS
    assert "cublas64_12.dll" in found["message"]
    assert "CPU" in found["message"] and "slower" in found["message"]
    assert set(found) == {"code", "reason", "requested_device", "device", "compute_type", "message"}
    assert all(isinstance(v, str) for v in found.values())


def test_payload_for_an_auto_choice_that_found_an_unusable_gpu():
    found = tr.gpu_fallback_warning(_eff(requested="auto", reason="CUDA is not usable: driver too old"))
    assert found is not None and found["requested_device"] == "auto"
    assert "driver too old" in found["message"]


def test_payload_without_a_reason_still_explains_the_slowdown():
    found = tr.gpu_fallback_warning(_eff(reason=""))
    assert found is not None and found["reason"] == ""
    assert "slower" in found["message"] and "Reason" not in found["message"]


@pytest.mark.parametrize("eff", [
    _eff(device="cuda", requested="cuda", downgraded=False, reason="", compute="float16"),  # normal GPU run
    _eff(device="cpu", requested="cpu", downgraded=False, reason=""),                       # CPU was asked for
    _eff(device="cpu", requested="auto", downgraded=False, reason=""),                      # CPU-only computer
    _eff(device="cuda", requested="cuda", downgraded=True, reason="", compute="int8_float16"),  # CUDA retry, still GPU
    _eff(device="cpu", requested="cpu", downgraded=True, reason="x"),                       # never a GPU request
    _eff(device="unknown", requested="", downgraded=True, reason="x"),                      # an engine with no device
])
def test_payload_is_none_unless_a_gpu_request_ended_on_the_cpu(eff):
    assert tr.gpu_fallback_warning(eff) is None


def test_payload_reason_is_one_bounded_line():
    long_reason = "line one\n\n   line  two " + "x" * 5000
    found = tr.gpu_fallback_warning(_eff(reason=long_reason))
    assert found is not None
    assert "\n" not in found["reason"] and "  " not in found["reason"]
    assert found["reason"].startswith("line one line two xxx")
    assert len(found["reason"]) <= 600 and found["reason"].endswith("...")


# --- the worker event --------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _fresh_worker_state(monkeypatch):
    monkeypatch.setattr(worker, "_gpu_fallback_reported", None)


def _run_worker(monkeypatch, capsys, commands: list[dict[str, Any]], *, effective) -> list[dict[str, Any]]:
    """Drive ``worker.main()`` with ``effective`` as the device probe (a value or a callable)."""
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "get_effective_device", effective if callable(effective) else (lambda: effective))
    lines = "".join(json.dumps(c) + "\n" for c in commands + [{"action": "shutdown"}])
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    assert worker.main() == 0
    return [json.loads(l) for l in capsys.readouterr().out.strip().splitlines() if l.strip()]


def _warnings(events):
    return [e for e in events if e["event"] == "warning"]


def test_worker_says_so_once_right_after_ready_when_the_load_fell_back(monkeypatch, capsys):
    events = _run_worker(monkeypatch, capsys, [], effective=_eff())
    names = [e["event"] for e in events]
    assert names.index("ready") < names.index("warning")
    (warning,) = _warnings(events)
    assert warning["code"] == "gpu_fallback_cpu"
    assert warning["requested_device"] == "cuda" and warning["device"] == "cpu"
    assert warning["reason"] == CUBLAS
    assert "cublas64_12.dll" in warning["message"]
    ready = next(e for e in events if e["event"] == "ready")
    assert ready["downgraded"] is True  # the frozen ready fields are untouched


@pytest.mark.parametrize("eff", [
    _eff(device="cuda", requested="cuda", downgraded=False, reason="", compute="float16"),
    _eff(device="cpu", requested="cpu", downgraded=False, reason=""),
])
def test_worker_stays_quiet_on_a_normal_gpu_or_a_requested_cpu_run(monkeypatch, capsys, eff):
    monkeypatch.setattr(worker, "transcribe", lambda task, p, l, language_cb=None: p(10))
    events = _run_worker(monkeypatch, capsys, [{"action": "transcribe", "file_path": "x.wav"}], effective=eff)
    assert _warnings(events) == []
    assert any(e["event"] == "done" for e in events)


def test_worker_says_it_once_not_per_progress_or_per_task(monkeypatch, capsys):
    def fake_transcribe(task, progress_cb, log_cb, language_cb=None):
        for percent in (10, 50, 90):
            progress_cb(percent)

    monkeypatch.setattr(worker, "transcribe", fake_transcribe)
    commands = [{"action": "transcribe", "file_path": f"{n}.wav", "task_id": n} for n in ("a", "b")]
    events = _run_worker(monkeypatch, capsys, commands, effective=_eff())
    assert len(_warnings(events)) == 1
    assert sum(e["event"] == "done" for e in events) == 2


def test_worker_reports_a_fallback_that_happens_in_the_middle_of_a_task(monkeypatch, capsys):
    """A CUDA decode failure reloads the model on the CPU after ``ready`` was sent."""
    state = {"eff": _eff(device="cuda", requested="cuda", downgraded=False, reason="", compute="float16")}

    def fake_transcribe(task, progress_cb, log_cb, language_cb=None):
        progress_cb(10)
        state["eff"] = _eff(reason="CUDA decoding failed during transcription")
        progress_cb(20)
        progress_cb(30)

    monkeypatch.setattr(worker, "transcribe", fake_transcribe)
    events = _run_worker(monkeypatch, capsys, [{"action": "transcribe", "file_path": "x.wav"}],
                         effective=lambda: state["eff"])
    names = [e["event"] for e in events]
    (warning,) = _warnings(events)
    assert warning["reason"] == "CUDA decoding failed during transcription"
    first_progress = names.index("progress")
    assert names.index("ready") < first_progress < names.index("warning") < names.index("done")
    assert names[names.index("warning") + 1] == "progress"  # sent before the progress that revealed it


def test_worker_says_it_again_when_the_fallback_changes(monkeypatch, capsys):
    state = {"eff": _eff(reason="first reason")}

    def fake_transcribe(task, progress_cb, log_cb, language_cb=None):
        progress_cb(10)
        state["eff"] = _eff(device="cuda", downgraded=False, reason="", compute="float16")  # GPU came back
        progress_cb(20)
        state["eff"] = _eff(reason="second reason")
        progress_cb(30)

    monkeypatch.setattr(worker, "transcribe", fake_transcribe)
    events = _run_worker(monkeypatch, capsys, [{"action": "transcribe", "file_path": "x.wav"}],
                         effective=lambda: state["eff"])
    assert [w["reason"] for w in _warnings(events)] == ["first reason", "second reason"]


def test_a_failing_device_probe_never_costs_the_ready_or_the_result(monkeypatch, capsys):
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:  # the ready probe works, every later probe raises
            raise RuntimeError("probe exploded")
        return _eff(device="cuda", requested="cuda", downgraded=False, reason="", compute="float16")

    monkeypatch.setattr(worker, "transcribe", lambda task, p, l, language_cb=None: p(10))
    events = _run_worker(monkeypatch, capsys, [{"action": "transcribe", "file_path": "x.wav"}], effective=flaky)
    assert _warnings(events) == []
    assert [e["event"] for e in events if e["event"] in ("ready", "done")] == ["ready", "done"]


def test_a_warning_that_cannot_be_written_never_fails_the_task(monkeypatch, capsys):
    real_emit = worker.emit

    def emit(event, **payload):
        if event == "warning":
            raise RuntimeError("stdout closed for warnings")
        real_emit(event, **payload)

    monkeypatch.setattr(worker, "emit", emit)
    monkeypatch.setattr(worker, "transcribe", lambda task, p, l, language_cb=None: p(10))
    events = _run_worker(monkeypatch, capsys, [{"action": "transcribe", "file_path": "x.wav"}], effective=_eff())
    assert any(e["event"] == "done" for e in events)
    assert not any(e["event"] == "error" for e in events)


def test_the_module_docstring_lists_the_new_event():
    doc = worker.__doc__ or ""
    assert "``warning``" in doc and "gpu_fallback_cpu" in doc


def test_worker_reports_gpu_restored_once_after_cpu(monkeypatch):
    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **kw: events.append((event, kw)))
    gpu = _eff(device="cuda", compute="float16", downgraded=False, reason="")
    worker._report_gpu_fallback(gpu)
    worker._report_gpu_fallback(_eff(reason="CUDA ran out of memory while transcribing"))
    worker._report_gpu_fallback(gpu)
    worker._report_gpu_fallback(gpu)
    assert [name for name, _ in events] == ["warning", "gpu_restored"]
    assert events[-1][1]["compute_type"] == "float16"
