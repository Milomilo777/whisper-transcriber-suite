"""try_sample_clip must re-check the queue after its blocking gate.

Every enqueue path re-checks for a duplicate AFTER the transcribe gates
(add() at `_same_job_active`, _rerun_task/_bulk_rerun at
`_active_dup_in_queue`, queue_transcript_comparison with "another job was
queued while readiness showed a dialog"). try_sample_clip checked only
BEFORE `_ensure_transcribe_ready`, whose modals pump the event loop for
minutes — a copy of the sample queued meanwhile (a viewer comparison rerun
of the sample, a watched folder pointed at the data folder) then got a
second task, and two workers raced on the same output files.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.app import App


@pytest.fixture()
def sample_path(monkeypatch: pytest.MonkeyPatch) -> str:
    path = "C:/data/sample/clip.mp4"
    monkeypatch.setattr(
        "core.sample_clip.prepare_working_copy", lambda: path
    )
    monkeypatch.setattr(
        "core.sample_clip.SAMPLE_CLIP_LANGUAGE", "en", raising=False
    )
    return path


def _fake_app(queue: list) -> SimpleNamespace:
    selects: list[object] = []
    fake = SimpleNamespace(
        queue=queue, log=lambda *_a, **_k: None,
        pb={"value": 1},
        nb=SimpleNamespace(select=selects.append), t2=object(),
        refresh=lambda: None,
    )
    fake.try_sample_clip = App.try_sample_clip.__get__(fake, App)
    return fake


def test_no_second_task_for_a_copy_queued_during_the_gate(
    sample_path: str,
) -> None:
    queue: list = []
    fake = _fake_app(queue)

    # The gate's modal pumps the event loop: another path (a viewer
    # comparison rerun of the sample) queues the same file meanwhile.
    def gate_pumps_events_and_queues() -> bool:
        queue.append(SimpleNamespace(file_path=sample_path, status="waiting"))
        return True

    fake._ensure_transcribe_ready = gate_pumps_events_and_queues

    fake.try_sample_clip()

    assert len(queue) == 1, "the sample must not be queued a second time"


def test_still_queues_freshly_after_the_gate(sample_path: str) -> None:
    queue: list = []
    fake = _fake_app(queue)
    fake._ensure_transcribe_ready = lambda: True

    fake.try_sample_clip()

    assert len(queue) == 1 and queue[0].file_path == sample_path


def test_early_check_still_skips_the_gate(sample_path: str) -> None:
    """Already queued -> nothing appended, and the gate never opens."""
    queue: list = [SimpleNamespace(file_path=sample_path, status="waiting")]
    fake = _fake_app(queue)
    called: list[bool] = []
    fake._ensure_transcribe_ready = lambda: called.append(True) or True

    fake.try_sample_clip()

    assert called == [] and len(queue) == 1
