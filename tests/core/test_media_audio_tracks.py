import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.task import TranscriptionTask, apply_run_options, task_run_options
from core import _checkpoint, convert, media_audio, transcriber
from core.media_audio import AudioTrack, default_audio_track
from app.app import App
from app.services.transcription_service import _dispatchable_sources, transcribe_command


def test_audio_track_round_trips_through_history_options():
    original = TranscriptionTask("lecture.mkv")
    original.audio_track = 1
    restored = TranscriptionTask(original.file_path)
    apply_run_options(restored, task_run_options(original))
    assert restored.audio_track == 1


def test_legacy_history_keeps_automatic_track():
    task = TranscriptionTask("lecture.mkv")
    apply_run_options(task, {})
    assert task.audio_track is None


def test_track_default_and_worker_command():
    tracks = [AudioTrack(0, "eng", "", 2, False), AudioTrack(1, "jpn", "Commentary", 1, True)]
    task = TranscriptionTask("lecture.mkv")
    task.audio_track = default_audio_track(tracks)
    assert transcribe_command(task)["audio_track"] == 1
    assert default_audio_track(tracks[:1]) == 0


def test_checkpoint_rejects_another_track_and_supports_legacy():
    task = TranscriptionTask("lecture.mkv")
    assert transcriber._checkpoint_track_problem(task, {}) == ""
    task.audio_track = 1
    assert transcriber._checkpoint_track_problem(task, {"audio_track": 0})
    assert transcriber._checkpoint_track_problem(task, {"audio_track": True})
    assert transcriber._checkpoint_track_problem(task, {})
    assert transcriber._checkpoint_track_problem(task, {"audio_track": 1}) == ""


def test_completed_resume_prepares_saved_track_for_postprocessing(tmp_path, monkeypatch):
    source = tmp_path / "lesson.mkv"
    source.touch()
    temp = tmp_path / "chosen.wav"
    with wave.open(str(temp), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x01\x00" * 32000)
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(transcriber, "config", {"output_formats": ["json"]})
    _checkpoint.write_checkpoint(
        str(source), backend="faster_whisper", model_name="tiny", language="en",
        language_probability=1, cfg_fingerprint="old", last_end_time=1,
        segments=[{"start": 0, "end": 1, "text": "Saved text"}],
        checkpoint_time=time.time(), transcription_completed=True, audio_track=1,
    )
    seen = []

    def prepare(path, ordinal, folder, cancelled):
        seen.append((path, ordinal))
        return temp

    def postprocess(task, *args):
        assert Path(transcriber._audio_input(task)) == temp
        return 0

    monkeypatch.setattr(media_audio, "prepare_audio_track", prepare)
    monkeypatch.setattr(transcriber, "_run_post_pipeline", postprocess)
    task = TranscriptionTask(str(source))
    assert transcriber.resume_transcription(task)
    assert seen == [(str(source), 1)]
    assert not temp.exists()
    assert '"audio_track": 1' in source.with_suffix(".json").read_text(encoding="utf-8")


def test_alternative_tracks_queue_separately_but_share_an_execution_slot():
    first = TranscriptionTask("lecture.mkv")
    first.audio_track = 0
    second = TranscriptionTask("lecture.mkv")
    second.audio_track = 1
    unrelated = TranscriptionTask("other.mkv")
    app = SimpleNamespace(queue=[first])
    assert not App._same_job_active(app, second)
    assert App._same_job_active(app, first)
    first.status = "paused"
    assert _dispatchable_sources([second, unrelated], [first]) == [unrelated]
    first.status = "cancelled"
    assert _dispatchable_sources([second, unrelated], [first]) == [unrelated]
    first.status = "waiting"
    assert _dispatchable_sources([first, second, unrelated], []) == [first, unrelated]


def test_json_conversion_retains_track():
    assert convert._parse_json('[{"start":0,"end":1,"text":"Hi","audio_track":1}]', "clip.json")[0][
        "audio_track"
    ] == 1


@pytest.mark.parametrize("ordinal", [1, 2, 10**30])
def test_a_track_the_file_does_not_have_is_named_with_the_tracks_it_has(tmp_path, ordinal):
    source = tmp_path / "one.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x01\x00" * 16000)
    folder = tmp_path / "work"
    folder.mkdir()
    with pytest.raises(media_audio.AudioPreparationError) as caught:
        media_audio.prepare_audio_track(str(source), ordinal, folder, lambda: False)
    assert str(caught.value) == (
        f"Audio track {ordinal} does not exist: this file has 1 audio track(s), numbered from 0.")
    assert not list(folder.iterdir())
    assert media_audio.prepare_audio_track(str(source), 0, folder, lambda: False).is_file()
