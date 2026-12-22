"""Why a transcription was cancelled, as the usage row names it."""
from __future__ import annotations

import time
import types
from pathlib import Path
from queue import Queue
from typing import Any

import pytest

from app.services import transcription_service as ts
from core import stats
from core.history import HistoryDB


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(stats, "post_stats_async", lambda _c, payload, **_k: sent.append(payload) or True)
    monkeypatch.setattr(stats, "install_id_for", lambda _c: "")
    db = HistoryDB(tmp_path / "history.db")
    rid = db.insert_transcription(str(tmp_path / "talk.wav"), language="en")
    task = types.SimpleNamespace(status="running", history_id=rid, file_path=str(tmp_path / "talk.wav"),
                                 start_time=time.time() - 30, cancelled=False)
    config = {"transcribe_backend": "faster_whisper", "whisper_model": "small", "model_choice": "quick_start"}
    app = types.SimpleNamespace(after=lambda _ms, _fn: None, workers=[], worker_events=Queue(), history=db,
                                log=lambda _m: None, app_config=config)
    svc = ts.TranscriptionService(app)  # type: ignore[arg-type]
    worker = {"id": 1, "task": task, "process": None, "device": "cpu", **svc._engine_snapshot(),
              "spawn_model_choice": "quick_start"}
    app.workers.append(worker)
    monkeypatch.setattr(svc, "active_workers", lambda: [worker])
    monkeypatch.setattr(svc, "_stop_workers", lambda *_a, **_k: None)
    yield types.SimpleNamespace(svc=svc, app=app, task=task, worker=worker, sent=sent)
    db.close()


def _reason(s: Any) -> str:
    s.svc._post_usage_stats(s.task, 0, 0.0, s.worker, status="cancelled")
    return s.sent[-1]["cancel_reason"]


def test_a_cancel_click_is_the_user(setup: Any) -> None:
    setup.task.status, setup.task.cancelled = "cancelled", True
    setup.svc.stop_all()
    assert _reason(setup) == "user"
    assert setup.sent[-1]["model_choice"] == "quick_start"


@pytest.mark.parametrize(("change", "reason"), [
    ({"whisper_model": "tiny"}, "model_changed"), ({"transcribe_backend": "whisper_cpp"}, "model_changed"),
    ({}, "other"),
])
def test_a_stop_by_the_app_compares_the_loaded_model(setup: Any, change: dict[str, str], reason: str) -> None:
    setup.app.app_config.update(change, model_choice="manual")
    setup.svc.stop_all()
    ts._mark_stopped_by_app(setup.task)
    assert _reason(setup) == reason
    assert setup.sent[-1]["model_choice"] == "quick_start"  # the running worker's, not the new pick


def test_app_exit_reports_the_interrupted_job_once(setup: Any) -> None:
    setup.svc.stop_all(cancel_running=True)
    assert setup.svc.settle_done_on_exit(wait_s=0) == 0
    assert setup.svc.settle_done_on_exit(wait_s=0) == 0
    assert [(r["status"], r["cancel_reason"]) for r in setup.sent] == [("cancelled", "app_closed")]


def test_app_exit_keeps_an_earlier_cancel_click(setup: Any) -> None:
    setup.task.status, setup.task.cancelled = "cancelled", True
    setup.svc.stop_all(cancel_running=True)
    setup.svc.settle_done_on_exit(wait_s=0)
    assert [r["cancel_reason"] for r in setup.sent] == ["user"]


def test_app_exit_does_not_report_a_finished_job(setup: Any, tmp_path: Path) -> None:
    out = tmp_path / "talk.srt"
    out.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
    setup.app.worker_events.put({"event": "done", "_worker_id": 1, "outputs": [str(out)], "word_count": 1,
                                 "task_id": ts.task_correlation_id(setup.task)})
    setup.svc.stop_all(cancel_running=True)
    assert setup.svc.settle_done_on_exit(wait_s=0.5) == 1
    assert setup.sent == []
