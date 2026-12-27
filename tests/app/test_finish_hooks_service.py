"""finish_task hands a FINISHED job to core.finish_hooks, after it is saved.

Windowless: the app is a plain namespace (same shape as test_star_bar.py).
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.transcription_service import TranscriptionService
from core import finish_hooks


def _task(**over: Any) -> SimpleNamespace:
    base: dict[str, Any] = dict(
        status="running", cancelled=False, end_time=None, start_time=time.time(),
        output_paths=["C:/m/clip.srt", "C:/m/clip.json"], file_path="C:/m/clip.mp4",
        history_id=7, source_download=None, detected_language="de",
        speed_model="large-v3", audio_duration=42.0, word_count=5,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _finish(task: Any, config: dict[str, Any], events: list[str], *, keep_status=False):
    app = SimpleNamespace(
        app_config=config, update_overall_progress=lambda: None,
        show_last_result=lambda t: events.append("card"),
        note_job_success=lambda: None, history=None,
        log=lambda *_a, **_k: None,
    )
    svc = TranscriptionService(app)  # type: ignore[arg-type]
    svc._post_usage_stats = lambda *a, **k: None  # type: ignore[method-assign]
    svc.finish_task({"task": task, "temporary": False}, keep_status=keep_status)


@pytest.fixture()
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict, finish_hooks.FinishedJob]]:
    seen: list[tuple[dict, finish_hooks.FinishedJob]] = []
    monkeypatch.setattr(finish_hooks, "deliver_async",
                        lambda cfg, job: seen.append((dict(cfg), job)))
    return seen


def test_a_finished_job_is_delivered_after_the_result_card(calls, monkeypatch) -> None:
    events: list[str] = []
    monkeypatch.setattr(finish_hooks, "deliver_async",
                        lambda cfg, job: events.append("hooks"))
    _finish(_task(), {"obsidian_vault_dir": "C:/vault"}, events)
    assert events == ["card", "hooks"]


def test_the_job_carries_the_facts(calls) -> None:
    _finish(_task(), {"obsidian_vault_dir": "C:/vault"}, [])
    (cfg, job), = calls
    assert cfg["obsidian_vault_dir"] == "C:/vault"
    assert job.title == "clip" and job.source == "C:/m/clip.mp4"
    assert job.status == "finished" and job.language == "de"
    assert job.model == "large-v3" and job.duration == 42.0
    assert job.output_paths == ["C:/m/clip.srt", "C:/m/clip.json"]
    assert job.job_id == "h7"


def test_a_downloaded_source_reports_its_link(calls, tmp_path) -> None:
    text = tmp_path / "clip.srt"
    text.write_text("1", encoding="utf-8")
    dl = SimpleNamespace(url="https://example.com/v", status="done",
                         make_subbed_video=False, transcription_task=None)
    app_cfg = {"finish_webhook_url": "https://example.com/hook"}
    _finish(_task(source_download=dl, output_paths=[str(text)]), app_cfg, [])
    assert calls[0][1].source == "https://example.com/v"


def test_nothing_set_means_nothing_runs(calls) -> None:
    _finish(_task(), {}, [])
    assert calls == []


@pytest.mark.parametrize("task_kw,keep", [
    ({"status": "error"}, True),
    ({"cancelled": True}, False),
    ({"open_when_done": True}, False),
])
def test_unfinished_cancelled_and_sample_jobs_are_not_delivered(calls, task_kw, keep) -> None:
    _finish(_task(**task_kw), {"obsidian_vault_dir": "C:/vault"}, [], keep_status=keep)
    assert calls == []


def test_a_failing_hand_off_cannot_break_the_job(monkeypatch) -> None:
    def boom(cfg, job):
        raise RuntimeError("boom")
    monkeypatch.setattr(finish_hooks, "deliver_async", boom)
    task = _task()
    _finish(task, {"obsidian_vault_dir": "C:/vault"}, [])
    assert task.status == "finished"


def test_the_save_in_advanced_writes_the_settings(monkeypatch) -> None:
    from app.dialogs import advanced as adv
    from tests.core.test_advanced_simplified import _base_cfg, _fake_app, _fake_dialog, _V

    cfg = _base_cfg()
    from tkinter import messagebox
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: None)
    monkeypatch.setattr(adv, "save_config", lambda _c: None)
    adv.AdvancedDialog._save_and_close(  # type: ignore[arg-type]
        _fake_dialog(
            _fake_app(cfg),
            _obsidian_vault_dir=_V("  D:\\Vault "),
            _finish_webhook_url=_V(" https://example.com/h "),
            _finish_webhook_secret=_V(" dummy-credential-A "),
            _finish_webhook_include_text=_V(True),
        )
    )
    assert cfg["obsidian_vault_dir"] == "D:\\Vault"
    assert cfg["finish_webhook_url"] == "https://example.com/h"
    assert cfg["finish_webhook_secret"] == "dummy-credential-A"
    assert cfg["finish_webhook_include_text"] is True


@pytest.mark.parametrize("vault,include_text", [(True, False), (False, True), (True, True), (False, False)])
def test_pdf_only_hands_final_cues_to_the_vault_and_opted_in_webhook(
        tmp_path, monkeypatch, capsys, vault, include_text):
    import io
    import json
    import sys
    from core import offline, transcriber, worker
    from core.task import TranscriptionTask
    from app.services.transcription_service import _WORKER_LINE_MAX_CHARS
    from tests.app.test_transcription_dispatch_and_startup_errors import _app, _idle_worker

    folder = tmp_path / "vault"
    folder.mkdir()
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.status = "waiting"
    slot = dict(_idle_worker(), token="slot", temporary=False)
    app = _app(workers=[slot], queue=[task], history=None, refresh=lambda: None,
               show_last_result=lambda t: None, note_job_success=lambda: None,
               refresh_download_queue=lambda: None, note_finished_language=lambda t: None)
    app.app_config = dict(transcriber.config)
    app.app_config.update(output_formats=["pdf"], obsidian_vault_dir=str(folder) if vault else "",
                          finish_webhook_url="https://example.org/hook",
                          finish_webhook_include_text=include_text)
    svc = TranscriptionService(app)
    commands, bodies = [], []
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda w, t, c: commands.append(c))
    monkeypatch.setattr(svc, "_post_usage_stats", lambda *args: None)
    monkeypatch.setattr(finish_hooks, "deliver_async", finish_hooks.deliver)
    monkeypatch.setattr(offline, "is_offline", lambda *args: False)
    monkeypatch.setattr(finish_hooks, "_default_opener", lambda req, t: bodies.append(json.loads(req.data)))
    monkeypatch.setattr(worker, "record", lambda: None)
    monkeypatch.setattr(worker, "setup_logging", lambda *a, **kw: None)
    svc.dispatch_waiting()
    lines = [dict(start=4, end=5, speaker="Sam", text="Hello \u0633\u0644\u0627\u0645")]

    def transcribe(source, *args, **kwargs):
        source.output_paths = transcriber._write_outputs(
            str(tmp_path / "talk"), lines, source.file_path, source.output_formats)

    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "transcribe", transcribe)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(commands[0]) + '\n{"action":"shutdown"}\n'))
    assert worker.main() == 0
    assert list(tmp_path.glob("talk.*")) == [tmp_path / "talk.pdf"]
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert any(e["event"] == "pdf_cues" for e in events) == (vault or include_text)
    for event in events:
        assert len(json.dumps(event)) <= _WORKER_LINE_MAX_CHARS
        if event["event"] in ("pdf_cues", "done"):
            if event["event"] == "pdf_cues":
                app.worker_events.put(dict(event, _token="slot", run_id="stale", data="[]"))
                app.worker_events.put(dict(event, _token="slot", task_id="stale", data="[]"))
                app.worker_events.put(dict(event, _token="slot", index=1, data="[]"))
                app.worker_events.put(dict(event, _token="slot", data=None))
            app.worker_events.put(dict(event, _token="slot"))
    svc._poll_once()
    assert task.status == "finished" and not task._pdf_parts
    assert bodies[0].get("transcript") == (lines[0]["text"] if include_text else None)
    note = folder / "talk.md"
    assert note.exists() == vault
    if vault:
        assert "**00:00:04** _Sam:_ " + lines[0]["text"] in note.read_text("utf-8")


def test_pdf_worker_limits_event_size_and_discards_incomplete_or_legacy_handoffs(monkeypatch):
    import json
    from core import worker
    from app.services.transcription_service import _WORKER_LINE_MAX_CHARS, _apply_done_metadata

    text = "\u0633" * 200000
    task = _task(run_id="test", output_paths=SimpleNamespace(pdf_segments=[dict(text=text)]))
    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **data: events.append(data))
    count = worker._pdf_handoff(task, "h7")
    assert count == len(events) > 1
    assert all(len(json.dumps(event)) < _WORKER_LINE_MAX_CHARS for event in events)
    task.cancelled = True
    assert worker._pdf_handoff(task, "h7") == 0
    parts = [event["data"] for event in events]
    assert json.loads("".join(parts))[0]["text"] == text
    for done in ({}, {"pdf_parts": count + 1}):
        task._pdf_parts = parts
        _apply_done_metadata(task, done)
        assert not task._pdf_parts
