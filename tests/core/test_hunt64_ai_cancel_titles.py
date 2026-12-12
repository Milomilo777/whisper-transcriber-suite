"""Apply cancellation between title requests without a real model or worker."""
from types import SimpleNamespace

from core.task import TranscriptionTask
from tests.core.test_chapters_sidecar_template import transcriber  # noqa: F401


def test_no_new_chapter_requests_after_worker_cancel(transcriber, monkeypatch, tmp_path):
    from core import worker

    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    calls = []

    def ask(text, question):
        calls.append(text)
        if len(calls) == 1:
            worker._apply_control("cancel", task)
        return "A short title"

    monkeypatch.setattr(transcriber, "_maybe_get_llm_runner", lambda: SimpleNamespace(ask=ask))
    monkeypatch.setattr(transcriber, "config", {
        "auto_chapters_enabled": True, "ai_enabled": True, "llm_provider": "remote",
        "hallucination_detect_enabled": False, "chapter_min_seconds": 5, "chapter_gap_seconds": 2,
    })
    segments = [
        {"start": 0.0, "end": 7.0, "text": "Opening remarks."},
        {"start": 12.0, "end": 19.0, "text": "Later discussion."},
    ]
    transcriber._run_post_pipeline(task, segments, "en", None)
    assert task.cancelled
    assert calls == ["Opening remarks."]
    assert not task._chapters_for_writer


def test_cancel_while_loading_skips_even_the_first_title():
    from core import chapters

    calls = []
    result = chapters.build_chapters(
        [{"start": 0., "end": 10., "text": "Intro"}],
        runner=SimpleNamespace(ask=lambda *args: calls.append(args)), cancelled=lambda: True,
    )
    assert calls == [] and result == []
