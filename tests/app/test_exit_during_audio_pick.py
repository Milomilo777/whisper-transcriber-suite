"""The audio-track picker's wait can span the app teardown: stop queueing.

``choose_queued_audio`` blocks in ``wait_window`` when a file has several
audio tracks, and the exit path runs inside that loop and destroys the root.
When the picker then returns, ``add`` / ``_bulk_enqueue`` used to go on and
queue the task and touch the destroyed widgets (tab select, console log,
tree rebuild) — the same post-teardown continuation the model-download and
Advanced dialogs had (see test_exit_during_modal.py).
"""
from __future__ import annotations

from types import SimpleNamespace

import app.dialogs.media_audio as media_audio
from app.app import App
from core.task import TranscriptionTask


def _closing_during_pick(monkeypatch, fake: SimpleNamespace) -> None:
    """Stub the picker: it returns True and, like the real exit, sets _closing."""

    def _pick(_master: object, _task: TranscriptionTask) -> bool:
        fake._closing = True  # the exit ran inside the picker's wait_window
        return True

    monkeypatch.setattr(media_audio, "choose_queued_audio", _pick)


def test_add_queues_nothing_after_the_teardown(monkeypatch, tmp_path, run_batch_checks_inline) -> None:
    media = tmp_path / "clip.mp3"
    media.write_bytes(b"x")
    selected: list[object] = []
    fake = SimpleNamespace(
        _closing=False,
        fv=SimpleNamespace(get=lambda: str(media)),
        queue=[],
        pb={"value": 50},
        nb=SimpleNamespace(select=selected.append),
        t2="t2",
        log=lambda *_a: None,
        refresh=lambda: None,
    )
    fake._confirm_english_only_model = lambda: True  # skip the english-only ask
    fake._ensure_transcribe_ready = lambda: True
    fake._apply_task_options = lambda _task: True
    fake._same_job_active = lambda _task: False
    _closing_during_pick(monkeypatch, fake)

    run_batch_checks_inline(fake)
    App.add(fake)  # type: ignore[arg-type]

    assert fake.queue == [], "nothing may be queued once the app is closing"
    assert selected == []


def test_bulk_enqueue_skips_the_post_teardown_refresh(monkeypatch, tmp_path, run_batch_checks_inline) -> None:
    media = tmp_path / "clip.mp3"
    media.write_bytes(b"x")
    refreshed: list[bool] = []
    fake = SimpleNamespace(
        _closing=False,
        queue=[],
        pb={"value": 50},
        nb=SimpleNamespace(select=lambda _t: None),
        t2="t2",
        log=lambda *_a: None,
        refresh=lambda: refreshed.append(True),
    )
    fake._confirm_english_only_model = lambda: True
    fake._ensure_transcribe_ready = lambda: True
    fake._apply_task_options = lambda _task: True
    fake._same_job_active = lambda _task: False
    _closing_during_pick(monkeypatch, fake)

    App._bulk_enqueue(run_batch_checks_inline(fake), [str(media)])  # type: ignore[arg-type]
    assert fake.queue == []
    assert refreshed == [], "no tree rebuild (or other Tk work) after the teardown"
