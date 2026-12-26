"""The repaired Live file and a subsequent smaller retry should agree on marks."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services.transcription_service import (
    SmallerModelRetryPlan, prepare_smaller_model_retry_task, transcribe_command,
)
from core import _checkpoint, media_audio
from core.task import TranscriptionTask


@pytest.mark.parametrize("case", ["identical", "full", "short", "unknown", "replaced", "plain"])
def test_repair_keeps_marks_only_on_original_timeline(tmp_path, monkeypatch, case):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    source = tmp_path / "گفت‌وگو 中文.wav"
    source.write_bytes(Path("tests/fixtures/audio/tone_440hz_2s.wav").read_bytes())
    failed = TranscriptionTask(str(source))
    failed.source_identity = media_audio.repair_identity(source)
    failed.source_digest = media_audio.recording_digest(source)
    failed.status, failed.can_repair_audio = "error", True
    if case == "short":
        # A retry has a dispatch owner and a saved marks receipt.
        failed.retry_output_id = "abcd" * 3
    if case != "plain":
        failed.live_marks = [.07, 1.6]
    if case == "replaced":
        source.write_bytes(b"other take")
    repair = tmp_path / "repaired-audio-123-abcd1234.wav"
    data = source.read_bytes()
    repair.write_bytes(data if case == "identical" else data[:-1] + b"0")
    copy = media_audio.RepairedAudio(
        repair, 1. if case == "short" else 2.,
        None if case in ("identical", "unknown") else 2.,
        original=media_audio.repair_identity(source),
    )
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr("app.dialogs.media_audio.offer_repaired_audio", lambda *args: copy)
    app = SimpleNamespace(queue=[failed], _selected_tasks=lambda: [failed], log=Mock(),
                          _active_dup_in_queue=lambda _: False, refresh=Mock())
    App._repair_selected_task(app)
    repaired, = app.queue
    assert repaired is not failed and repaired.retry_output_id == failed.retry_output_id
    expected = [.07, 1.6] if case in ("identical", "full") else []
    assert repaired.live_marks == expected and repaired.live_marks is not failed.live_marks
    assert ("mark" in str(app.log.call_args_list).lower()) == bool(failed.live_marks and not expected)
    retry = prepare_smaller_model_retry_task(repaired, SmallerModelRetryPlan("faster_whisper", "tiny", "tiny"))
    assert transcribe_command(retry).get("live_marks", []) == expected
