"""Allocation failures the memory-limit reproduction showed, each recognised as one closed code.

A Windows job-object commit limit was put on a faster-whisper run at four moments (model load, audio decode and
speech detection, the first decoded window, later windows). These are the failures it produced that the failure
clue did not yet recognise as running out of memory.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from core import failure_clue as clue
from core import worker
from core._errors import OUT_OF_MEMORY_NOTE
from tests.core.test_telemetry_v2 import assert_closed
from tests.core.test_stderr_recovery_regressions import start_reader

OPENBLAS = "OpenBLAS error: Memory allocation still failed after 10 retries, giving up."
BLAS = "BLAS error: Memory allocation still failed after 10 retries, giving up."
ORT_PAD = ("[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Non-zero status code returned while running Pad node. "
           "Name:'/encoder/feature_extractor/padding/Pad' Status Message: bad allocation")
ORT_FAIL = "[ONNXRuntimeError] : 1 : FAIL : bad allocation"


def _ort_error(name: str, message: str) -> BaseException:
    """An exception class living in onnxruntime's own module, as the real ones do (they derive from Exception)."""
    cls = type(name, (Exception,), {"__module__": "onnxruntime.capi.onnxruntime_pybind11_state"})
    return cls(message)


def _raised_from(module_name: str, exc: BaseException) -> BaseException:
    namespace = {"__name__": module_name, "exc": exc}
    exec("def generate():\n    raise exc", namespace)
    with pytest.raises(type(exc)) as caught:
        namespace["generate"]()
    return caught.value


# -- OpenBLAS ends the whole process with exit code 1 and one stderr line ---------------------------------------


@pytest.mark.parametrize("lines", [
    [OPENBLAS],
    [BLAS, OPENBLAS, OPENBLAS, OPENBLAS],
    ["earlier unrelated log", OPENBLAS, OPENBLAS],
    [OPENBLAS, "a later unrelated line"],
])
def test_openblas_allocation_exit_gets_a_closed_memory_code(lines):
    row = clue.stderr_clue(lines)
    assert row["observed_code"] == "blas_alloc_failed"
    assert row["exception_family"] == "MemoryError"
    assert row["failure_site"] == "parent.worker_exit"
    assert_closed(row)


@pytest.mark.parametrize("line", [
    "OpenBLAS warning: Memory allocation still failed after 10 retries, giving up.",
    "OpenBLAS error: Memory allocation still failed after 10 retries, giving up. private.wav",
    "OpenBLAS error: Memory allocation still failed after many retries, giving up.",
    "OpenBLAS error: Memory allocation still failed after 10 retries, giving up." + "x" * 3000,
    "my OpenBLAS error: Memory allocation still failed after 10 retries, giving up.",
])
def test_only_the_exact_openblas_line_counts(line):
    assert clue.stderr_clue([line]).get("observed_code", "none") == "none"


def test_a_later_event_of_the_live_worker_clears_the_openblas_clue(monkeypatch):
    import json

    worker_dict, events = start_reader(monkeypatch, [OPENBLAS + "\n", json.dumps({"event": "heartbeat"}) + "\n"])
    exited = next(e for e in events if e["event"] == "worker_exit")
    assert exited.get("observed_code") != "blas_alloc_failed"
    assert not worker_dict.get("stderr_clue")


def test_worker_that_exits_after_the_openblas_line_is_a_memory_failure(monkeypatch):
    from app.services import transcription_service as ts

    worker_dict, events = start_reader(monkeypatch, [OPENBLAS + "\n", OPENBLAS + "\n"], return_code=1)
    exited = next(e for e in events if e["event"] == "worker_exit")
    assert exited["return_code"] == 1
    task = SimpleNamespace(status="error", file_path="a.wav")
    ts._remember_failure_clue(task, worker_dict, event=exited, site="parent.worker_exit", exit_code=1)
    assert task.failure_clue["observed_code"] == "blas_alloc_failed"
    assert ts.is_memory_failure(task)


# -- ONNX Runtime (the speech detector) reports a failed allocation as its own exception -------------------------


@pytest.mark.parametrize("name,message", [("RuntimeException", ORT_PAD), ("Fail", ORT_FAIL)])
def test_onnxruntime_bad_allocation_gets_a_closed_memory_code(name, message):
    row = clue.worker_clue(_raised_from("faster_whisper.vad", _ort_error(name, message)))
    assert row["observed_code"] == "ort_bad_alloc"
    assert_closed(row)


@pytest.mark.parametrize("message", [
    "[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : Got invalid dimensions for input: input",
    "[ONNXRuntimeError] : 1 : FAIL : bad allocation of private.wav",
    "bad allocation",
    "[ONNXRuntimeError] : 1 : FAIL : bad allocation\nprivate",
])
def test_other_onnxruntime_messages_stay_unclassified(message):
    row = clue.worker_clue(_raised_from("faster_whisper.vad", _ort_error("Fail", message)))
    assert row["observed_code"] == "none"


def test_the_same_text_from_a_class_outside_onnxruntime_is_not_trusted():
    row = clue.worker_clue(_raised_from("faster_whisper.vad", RuntimeError(ORT_FAIL)))
    assert row["observed_code"] == "none"


@pytest.mark.parametrize("name,message", [("RuntimeException", ORT_PAD), ("Fail", ORT_FAIL)])
def test_onnxruntime_bad_allocation_gets_the_memory_advice(name, message):
    assert worker._job_error_message(_ort_error(name, message)).startswith(OUT_OF_MEMORY_NOTE)
    assert worker._job_error_message(_ort_error("Fail", "[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : bad")) == \
        "[ONNXRuntimeError] : 2 : INVALID_ARGUMENT : bad"


# -- oneDNN cannot create a memory object when the CPU decoder runs out of memory ---------------------------------


def test_onednn_memory_object_failure_is_the_cpu_out_of_memory_code():
    row = clue.worker_clue(_raised_from("faster_whisper.transcribe", RuntimeError("could not create a memory object")))
    assert row["observed_code"] == "ct2_cpu_oom"
    row = clue.worker_clue(_raised_from("faster_whisper.transcribe", RuntimeError("could not execute a primitive")))
    assert row["observed_code"] == "ct2_onednn_error"


def test_onednn_memory_object_failure_gets_the_memory_advice():
    assert worker._job_error_message(RuntimeError("could not create a memory object")).startswith(OUT_OF_MEMORY_NOTE)
    assert worker._job_error_message(RuntimeError("could not execute a primitive")) == "could not execute a primitive"


# -- NumPy's native allocation failures raised under a faster-whisper frame ----------------------------------------


def _numpy_error() -> BaseException:
    cls = type("_ArrayMemoryError", (MemoryError,), {"__module__": "numpy._core._exceptions"})
    return cls("Unable to allocate 938. KiB for an array with shape (1, 80, 3000) and data type float32")


@pytest.mark.parametrize("module,code", [
    ("faster_whisper.transcribe", "numpy_alloc_failed"),
    ("faster_whisper.audio", "numpy_alloc_failed"),
    ("unrelated", "none"),
])
def test_numpy_allocation_failure_needs_a_library_frame(module, code):
    row = clue.worker_clue(_raised_from(module, _numpy_error()))
    assert row["observed_code"] == code
    assert row["exception_family"] == "MemoryError"


# -- the app treats the new codes as running out of memory ---------------------------------------------------------


@pytest.mark.parametrize("code", ["blas_alloc_failed", "ort_bad_alloc", "ct2_cpu_oom"])
def test_new_codes_are_memory_failures_that_offer_a_smaller_model(code):
    from app.services import transcription_service as ts

    task = SimpleNamespace(status="error", failure_clue={"observed_code": code})
    assert ts.is_memory_failure(task)
    assert not ts.is_memory_failure(SimpleNamespace(status="error", failure_clue={"observed_code": "ct2_onednn_error"}))


def test_new_codes_are_registered():
    values = clue.registry()["fields"]["observed_code"]["values"]
    assert "blas_alloc_failed" in values and "ort_bad_alloc" in values
