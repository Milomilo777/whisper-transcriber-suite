"""On a CPU the app runs one transcription at a time unless the user set another number.

Two jobs at once on a CPU each load the model (about 3 GB) and share the cores, so both run at
half speed and the machine slows down (deep review of tabs 1-3, 2026-10-21). ``parallel_workers``
0 (the new default) means automatic: 1 until a worker reports a GPU, then 2. Older versions wrote
the old default 2 into every config.json, and no window ever offered the setting, so a stored 2
reads as automatic; any other number is the user's own and is kept.
"""
from __future__ import annotations

import json
import queue
from types import SimpleNamespace

import pytest

from app.services.transcription_service import TranscriptionService
from core import config


def _worker(device: str = "", ready: bool = True) -> dict:
    return {"id": 1, "process": SimpleNamespace(pid=111, poll=lambda: None),
            "ready": ready, "task": object(), "device": device}


def _svc(parallel_workers: int, workers: list) -> TranscriptionService:
    app = SimpleNamespace(workers=workers, queue=[], parallel_workers=parallel_workers,
                          worker_events=queue.Queue(), app_config={})
    return TranscriptionService(app)  # type: ignore[arg-type]


@pytest.mark.parametrize("configured, workers, expected", [
    (0, [], 1),                       # device not known yet: start one
    (0, [_worker("cpu")], 1),
    (0, [_worker("cuda")], 2),
    (0, [_worker("cuda", ready=False)], 1),  # still loading: no proof of a GPU yet
    (1, [_worker("cuda")], 1),        # the user's own number wins
    (3, [_worker("cpu")], 3),
])
def test_the_worker_limit(configured: int, workers: list, expected: int) -> None:
    assert _svc(configured, workers).worker_limit() == expected


def test_dispatch_starts_one_worker_on_an_unknown_device(monkeypatch) -> None:
    from core.task import TranscriptionTask

    svc = _svc(0, [])
    svc.app.queue = [TranscriptionTask("a.mp3"), TranscriptionTask("b.mp3")]
    started: list[bool] = []
    monkeypatch.setattr(svc, "start_worker", lambda temporary=False: started.append(temporary))
    monkeypatch.setattr(svc, "_retire_stale_idle_workers", lambda: None)
    svc.dispatch_waiting()
    assert started == [True]


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "config_path", lambda: str(tmp_path / "config.json"))
    monkeypatch.setattr(config, "fetch_online_config", lambda url: {})
    monkeypatch.setattr(config.platformdirs, "user_data_dir", lambda *a, **k: str(tmp_path / "data"))
    monkeypatch.setattr(config.platformdirs, "user_config_dir", lambda *a, **k: str(tmp_path / "config"))
    yield tmp_path


@pytest.mark.parametrize("stored, expected", [(None, 0), (2, 0), (1, 1), (4, 4)])
def test_the_stored_setting(isolated_config, stored, expected) -> None:
    data = {"theme": "dark"} if stored is None else {"parallel_workers": stored}
    (isolated_config / "config.json").write_text(json.dumps(data), encoding="utf-8")
    assert config.load_config(fetch_online=False)["parallel_workers"] == expected


@pytest.mark.parametrize("backend, expected", [
    ("cloud_stt", 2), ("google_cloud_stt", 2), ("nvidia_asr", 1), ("whisper_cpp", 1), ("faster_whisper", 1),
])
def test_cloud_engines_keep_two_jobs(backend: str, expected: int) -> None:
    """A cloud engine reports no device and waits on the network, not the cores (review of the
    batch, 2026-10-21): automatic keeps two jobs for it. whisper.cpp runs on the CPU."""
    svc = _svc(0, [_worker("cpu")])
    svc.app.app_config = {"transcribe_backend": backend}
    assert svc.worker_limit() == expected

@pytest.mark.parametrize("name,free,expected", [
    ("faster-whisper-large-v3", 8400, 1),  # after the first load on a 12 GB card
    ("Systran/faster-whisper-large-v3", None, 1),
    ("faster-whisper-large-v3", 20000, 2),
    ("faster-whisper-large-v3-turbo", 5400, 2),
    ("small", 5400, 2),
])
def test_automatic_gpu_queue_after_warmup(monkeypatch, capsys, name, free, expected):
    from core import hardware, transcriber
    from tests.core.test_gpu_fallback_gui import _gui, _send
    from tests.core.test_gpu_fallback_warning import _eff, _run_worker

    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(transcriber.config, "model", {"name": name})
    monkeypatch.setattr(hardware, "cuda_free_memory_mb", lambda: free)
    events = _run_worker(monkeypatch, capsys, [], effective=_eff("cuda", "cuda", False, "", "float16"))
    ready = next(e for e in events if e["event"] == "ready")
    service, app, worker, *_ = _gui({"model_name": name})
    _send(app, worker, **ready)
    service._poll_once()
    assert service.worker_limit() == expected
    app.parallel_workers = 3
    assert service.worker_limit() == 3
    app.parallel_workers = 0
    _send(app, worker, event="ready", device="cuda", compute_type="float16")
    service._poll_once()
    assert service.worker_limit() == 2


def test_large_gpu_worker_keeps_the_next_recording_waiting(monkeypatch):
    from core.task import TranscriptionTask

    first = TranscriptionTask("یک‌دو.wav")
    first.status = "running"
    second = TranscriptionTask("第二.wav")
    svc = _svc(0, [dict(_worker("cuda"), task=first, single_gpu_worker=True)])
    svc.app.queue = [first, second]
    started = []
    monkeypatch.setattr(svc, "start_worker", lambda temporary=False: started.append(temporary))
    monkeypatch.setattr(svc, "_retire_stale_idle_workers", lambda: None)
    svc.dispatch_waiting()
    assert started == [] and second.status == "waiting"


def test_second_large_worker_does_not_reserve_another_copy():
    first = _worker("cuda")
    second = dict(_worker("cuda"), id=2, single_gpu_worker=True)
    svc = _svc(0, [first, second])
    assert svc.worker_limit() == 2


def test_large_gpu_return_rechecks_batch_budget(monkeypatch):
    from core import hardware, transcriber, worker
    from tests.core.test_gpu_fallback_gui import _gui, _send
    from tests.core.test_gpu_fallback_warning import _eff

    monkeypatch.setitem(transcriber.config, "transcribe_backend", "faster_whisper")
    monkeypatch.setitem(transcriber.config, "model", {"name": "large-v3"})
    monkeypatch.setitem(transcriber.config, "batch_size", 32)
    monkeypatch.setattr(hardware, "cuda_free_memory_mb", lambda: free)
    service, app, row, *_ = _gui()
    monkeypatch.setattr(worker, "_gpu_fallback_reported", None)
    monkeypatch.setattr(worker, "emit", lambda event, **kw: _send(app, row, event=event, **kw))
    for free, expected in [(20000, 1), (30000, 2)]:
        worker._report_gpu_fallback(_eff(reason="CUDA ran out of memory while transcribing"))
        service._poll_once()
        assert service.worker_limit() == 1
        worker._report_gpu_fallback(_eff("cuda", "cuda", False, "", "float16"))
        service._poll_once()
        assert service.worker_limit() == expected
