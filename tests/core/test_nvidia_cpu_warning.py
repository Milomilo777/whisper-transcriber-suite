"""The NVIDIA ASR engine says it, too, when its GPU run ends on the CPU.

The faster-whisper engine reports a move to the CPU through ``EffectiveDevice.downgraded``, which the
worker turns into a ``warning`` event (code ``gpu_fallback_cpu``) and the HTTP/MCP server into a job
``warnings`` entry. The transformers-based NVIDIA ASR engine has its own CUDA out-of-memory fallback
(shorter pieces first, then the same piece on the CPU) that never set those fields, so a long file
silently ran for hours on the CPU. These tests pin that the engine reports that one fallback through
the same channels, and stays quiet where it cannot know better (a CPU request, or "auto" on a
computer where torch sees no GPU). Hermetic: no model, no torch.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from core import transcriber as tr
from core import worker
from core.backends import nvidia_asr as na

REASON = "CUDA ran out of memory while transcribing"


def _gpu_backend(monkeypatch, *, ooms: tuple[int, ...], rnnt: bool, device: str = "cuda:0"):
    """A loaded-looking backend on ``device`` whose inference fails with CUDA OOM on the given calls."""
    backend = na.NvidiaAsrBackend(config={})
    backend._ready = True
    backend._device = device
    backend._supports_word_ts = False
    calls: list[str] = []

    def infer(audio, **kwargs):
        calls.append(backend._device)
        if len(calls) in ooms:
            raise RuntimeError("CUDA out of memory.")
        return "piece" if rnnt else {"text": "piece"}

    if rnnt:
        backend._runner = infer
    else:
        backend._pipe = infer
    monkeypatch.setattr(na, "_decode_window", lambda *a: np.ones(4 * na.TARGET_SR))
    monkeypatch.setattr(na, "plan_chunks", lambda *a: [(0, 4), (4, 8), (8, 12)])
    monkeypatch.setattr(na, "speech_pieces", lambda audio: [(0, len(audio))])
    monkeypatch.setattr(na, "_import_torch_and_transformers", lambda: (SimpleNamespace(float32="f32"), None))
    monkeypatch.setattr(na, "_build_pipeline", lambda *a, **k: infer)
    monkeypatch.setattr(na, "_build_rnnt", lambda *a, **k: infer)
    return backend


def _warning_of(backend):
    return tr.gpu_fallback_warning(tr._backend_effective_device(backend))


def _select(monkeypatch, backend):
    """Make ``backend`` the engine the worker and the server read the device from."""
    monkeypatch.setitem(tr.config, "transcribe_backend", "nvidia_asr")
    monkeypatch.setattr(tr, "_ALT_BACKEND", backend)
    monkeypatch.setattr(tr, "_ALT_BACKEND_NAME", "nvidia_asr")


# --- the fallback is reported --------------------------------------------------------------------

@pytest.mark.parametrize("rnnt", [False, True])
def test_a_cuda_out_of_memory_move_to_the_cpu_is_reported(monkeypatch, rnnt):
    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=rnnt)
    assert _warning_of(backend) is None  # nothing before the failure
    backend.transcribe_to_segments("fake.wav", duration=12)
    assert backend.device == "cpu"
    assert backend.downgraded is True
    assert backend.requested_device == "cuda:0"
    assert backend.fallback_reason == REASON
    found = _warning_of(backend)
    assert found is not None
    assert found["code"] == tr.GPU_FALLBACK_WARNING_CODE == "gpu_fallback_cpu"
    assert (found["requested_device"], found["device"], found["reason"]) == ("cuda:0", "cpu", REASON)
    assert REASON in found["message"] and "slower" in found["message"]


def test_a_plain_cuda_request_names_cuda_as_the_requested_device(monkeypatch):
    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=False, device="cuda")
    backend.transcribe_to_segments("fake.wav", duration=12)
    found = _warning_of(backend)
    assert found is not None and found["requested_device"] == "cuda"


@pytest.mark.parametrize("ooms", [(), (2,)])
def test_a_gpu_run_and_a_shorter_pieces_retry_are_not_a_cpu_fallback(monkeypatch, ooms):
    # One out-of-memory error only halves the piece and stays on the GPU.
    backend = _gpu_backend(monkeypatch, ooms=ooms, rnnt=False)
    backend.transcribe_to_segments("fake.wav", duration=12)
    assert backend.device == "cuda:0" and backend.downgraded is False
    assert backend.fallback_reason == ""
    assert _warning_of(backend) is None


def test_a_cpu_error_is_not_reported_as_a_fallback(monkeypatch):
    backend = _gpu_backend(monkeypatch, ooms=(1, 2), rnnt=False, device="cpu")
    with pytest.raises(Exception):  # noqa: B017 - the CPU has nowhere to fall back to
        backend.transcribe_to_segments("fake.wav", duration=12)
    assert backend.downgraded is False and _warning_of(backend) is None


# --- load(): what the engine can and cannot know -------------------------------------------------

def _load(monkeypatch, *, device_cfg: str, cuda_available: bool):
    backend = na.NvidiaAsrBackend(config={"nvidia_asr_device": device_cfg})
    monkeypatch.setattr(backend, "prepare_engine", lambda *a, **k: True)
    torch = SimpleNamespace(float16="f16", float32="f32",
                            cuda=SimpleNamespace(is_available=lambda: cuda_available))
    monkeypatch.setattr(na, "_import_torch_and_transformers", lambda: (torch, lambda *a, **k: None))
    monkeypatch.setattr(na, "_build_pipeline", lambda *a, **k: (lambda audio, **kw: {"text": ""}))
    assert backend.load() is True
    return backend


@pytest.mark.parametrize(("device_cfg", "cuda_available", "device"), [
    ("cpu", True, "cpu"),      # the CPU was asked for
    ("cpu", False, "cpu"),
    ("auto", False, "cpu"),    # torch sees no GPU: cannot tell "no GPU" from "a GPU torch cannot use"
    ("auto", True, "cuda"),    # a normal GPU run
    ("cuda", True, "cuda"),
])
def test_loading_never_reports_a_fallback_it_cannot_observe(monkeypatch, device_cfg, cuda_available, device):
    backend = _load(monkeypatch, device_cfg=device_cfg, cuda_available=cuda_available)
    assert backend.device == device
    assert backend.downgraded is False and backend.fallback_reason == ""
    assert backend.requested_device == device
    assert _warning_of(backend) is None


def test_a_new_load_and_an_unload_forget_an_earlier_fallback(monkeypatch):
    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=False)
    backend.transcribe_to_segments("fake.wav", duration=12)
    assert _warning_of(backend) is not None
    backend.unload()
    assert backend.downgraded is False and backend.fallback_reason == "" and _warning_of(backend) is None

    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=False)
    backend.transcribe_to_segments("fake.wav", duration=12)
    monkeypatch.setattr(backend, "prepare_engine", lambda *a, **k: True)
    torch = SimpleNamespace(float16="f16", float32="f32", cuda=SimpleNamespace(is_available=lambda: True))
    monkeypatch.setattr(na, "_import_torch_and_transformers", lambda: (torch, lambda *a, **k: None))
    monkeypatch.setattr(na, "_build_pipeline", lambda *a, **k: (lambda audio, **kw: {"text": ""}))
    assert backend.load() is True
    assert backend.device == "cuda" and backend.downgraded is False and _warning_of(backend) is None


# --- the channels that carry it ------------------------------------------------------------------

def test_the_worker_sends_one_warning_event_for_the_fallback(monkeypatch):
    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=False)
    _select(monkeypatch, backend)
    monkeypatch.setattr(worker, "_gpu_fallback_reported", None)
    events: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(worker, "emit", lambda event, **fields: events.append((event, fields)))
    worker._report_gpu_fallback()  # the GPU is fine so far
    assert events == []
    backend.transcribe_to_segments("fake.wav", duration=12)
    worker._report_gpu_fallback()
    worker._report_gpu_fallback()  # a progress tick later: still one event
    assert [name for name, _ in events] == ["warning"]
    fields = events[0][1]
    assert fields["code"] == "gpu_fallback_cpu"
    assert (fields["requested_device"], fields["device"], fields["reason"]) == ("cuda:0", "cpu", REASON)


def test_a_server_job_lists_the_fallback_once(monkeypatch):
    import core.server as server_pkg
    from core.server import jobs as jobs_mod

    backend = _gpu_backend(monkeypatch, ooms=(2, 3), rnnt=False)
    _select(monkeypatch, backend)
    job = jobs_mod.Job(job_id="j1", kind="upload", formats=["srt"])
    task = jobs_mod._ServerTask(job)
    server_pkg._note_gpu_fallback(task, tr)
    assert job.warnings == []
    backend.transcribe_to_segments("fake.wav", duration=12)
    server_pkg._note_gpu_fallback(task, tr)
    server_pkg._note_gpu_fallback(task, tr)
    assert len(job.warnings) == 1
    assert REASON in job.warnings[0] and "CPU" in job.warnings[0]
    assert job.public_dict()["warnings"] == job.warnings
    assert jobs_mod.webhook_payload(job)["warnings"] == job.warnings


def test_the_docs_say_what_the_nvidia_engine_reports_and_what_it_cannot_know():
    from pathlib import Path

    arch = (Path(__file__).resolve().parents[2] / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "NVIDIA" in arch and "out of memory" in arch
    assert "torch" in arch and "cannot tell" in arch
