"""A time on the source timeline is not the duration of the clip."""
from types import SimpleNamespace

from app.services.transcription_service import TranscriptionService
from core import finish_hooks


def test_clip_duration_in_note_and_webhook_excludes_skipped_hour(tmp_path, monkeypatch):
    from core import transcriber

    task = SimpleNamespace(
        file_path=str(tmp_path / "hearing.wav"), clip_start=3600, clip_end=3610,
        speed_audio_s=10.0, no_speech=False, speed_model="small", history_id=12,
        language="en", output_paths=[str(tmp_path / "hearing.json")],
    )
    segments = [{"start": 0.0, "end": 10.0, "text": "We will adjourn."}]
    transcriber._offset_segments(segments, task.clip_start)
    transcriber._record_transcript_stats(task, segments)
    assert segments[0]["end"] == 3610
    captured = []
    monkeypatch.setattr(finish_hooks, "deliver_async", lambda cfg, job: captured.append(job))
    service = SimpleNamespace(app=SimpleNamespace(app_config={"obsidian_vault_dir": str(tmp_path)}))
    _, duration = TranscriptionService._derive_transcript_stats(service, task)
    TranscriptionService._run_finish_hooks(service, task, duration)

    job, = captured
    payload = finish_hooks.webhook_payload(job, include_text=False, segments=segments)
    note = finish_hooks.build_note(segments, job)
    assert (payload["duration_seconds"], "duration: 00:00:10" in note) == (10.0, True)
    assert task.audio_duration == 3610

    task.speed_audio_s = 0
    TranscriptionService._run_finish_hooks(service, task, duration)
    assert captured[-1].duration == 10
    task.no_speech = True
    TranscriptionService._run_finish_hooks(service, task, 10)
    assert len(captured) == 3 and captured[-1].duration == 10
