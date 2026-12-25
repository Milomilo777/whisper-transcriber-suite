"""A file that is added again goes on where its stopped transcription ended, if the person wants."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import app as desktop
from core import _checkpoint as cp, transcriber as tr
from core.task import TranscriptionTask
from tests.app.test_silent_file_at_add import app  # noqa: F401
from tests.core.test_transcription_endpoint_bounds import endpoint_case  # noqa: F401


@pytest.fixture
def track():
    return None


@pytest.fixture
def stopped(app, endpoint_case, monkeypatch, track):  # noqa: F811
    """The app and a recording whose transcription was stopped after its first words."""
    app.app_config = {**tr.config, "output_formats": ["srt"]}
    earlier = TranscriptionTask(str(endpoint_case.audio))
    earlier.audio_track = track
    tr._write_periodic_checkpoint(earlier, [{"start": 0.0, "end": 1.0, "text": "first words"}], 1.0, "en", 0.9, None)
    asked = []
    answer = SimpleNamespace(value=True)
    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **kw: asked.append(a) or answer.value)
    app.fv = SimpleNamespace(get=lambda: str(endpoint_case.audio))
    return SimpleNamespace(app=app, audio=endpoint_case.audio, asked=asked, answer=answer, case=endpoint_case,
                           saved=cp.recovery_header(str(endpoint_case.audio)))


@pytest.mark.parametrize("batch", [False, True])
def test_yes_goes_on_with_the_saved_part(stopped, batch):
    if batch:
        stopped.app._bulk_enqueue([str(stopped.audio)])
    else:
        stopped.app.add()
    assert stopped.asked == [("Resume", "Resume interrupted transcriptions?\n\ninput.wav")]
    task, = stopped.app.queue
    assert task.resume and task.resume_from_checkpoint == stopped.saved["resume_id"]


@pytest.mark.parametrize("track", [None, 0])
def test_the_engine_accepts_the_offered_part(stopped, monkeypatch):
    """The real resume, not only its flags: the saved words are in the result."""
    from tests.core.test_transcription_endpoint_bounds import Segment, install_model

    stopped.app.add()
    task, = stopped.app.queue
    install_model(monkeypatch, [Segment(0.2, 1.2, "last words", [])], duration=1.488)
    assert tr.resume_transcription(task)
    assert [row["text"].strip() for row in stopped.case.writes[-1]] == ["first words", "last words"]


def test_no_starts_again_and_keeps_the_saved_part(stopped):
    stopped.answer.value = False
    stopped.app.add()
    task, = stopped.app.queue
    assert not task.resume and not task.resume_from_checkpoint
    assert cp.recovery_header(str(stopped.audio)) == stopped.saved


@pytest.mark.parametrize("change", [
    {"language": "de"}, {"languages": ("en", "fa")}, {"whisper_task": "translate"}, {"clip_start": 1.0, "clip_end": 2.0},
    {"audio_track": 1},
])
def test_another_job_on_the_same_file_is_not_asked(stopped, change):
    def options(task):
        for name, value in change.items():
            setattr(task, name, value)
        return True

    stopped.app._apply_task_options = options
    stopped.app._bulk_enqueue([str(stopped.audio)])
    task, = stopped.app.queue
    assert stopped.asked == [] and not task.resume


@pytest.mark.parametrize("change", [
    {"model": {"name": "faster-whisper-tiny"}}, {"initial_prompt": "other names"}, {"transcribe_backend": "openvino"},
    {"vad_threshold": 0.9},
])
def test_other_settings_are_not_asked(stopped, change):
    stopped.app.app_config.update(change)
    stopped.app._engine_uses_whisper_model = lambda: False
    stopped.app._bulk_enqueue([str(stopped.audio)])
    task, = stopped.app.queue
    assert stopped.asked == [] and not task.resume
    assert cp.recovery_header(str(stopped.audio)) == stopped.saved


def test_a_changed_or_damaged_recording_is_not_asked(stopped):
    part, = cp.partials_dir().glob("*.json")
    text = part.read_bytes()
    part.write_bytes(text[:40])
    stopped.app._bulk_enqueue([str(stopped.audio)])
    part.write_bytes(text)
    stopped.audio.write_bytes(stopped.audio.read_bytes() + b"\0" * 32000)
    stopped.app.queue.clear()
    stopped.app._bulk_enqueue([str(stopped.audio)])
    assert stopped.asked == [] and not stopped.app.queue[0].resume


def test_an_unexpected_header_does_not_stop_the_file_from_being_added(stopped, monkeypatch):
    monkeypatch.setattr(cp, "recovery_header", lambda source: {**stopped.saved, "source_file_stamp": object()})
    monkeypatch.setattr(cp, "validate_checkpoint", lambda *a, **kw: 1 / 0)
    monkeypatch.setattr(cp, "matching_resume_source", lambda *a: str(stopped.audio))
    stopped.app.add()
    task, = stopped.app.queue
    assert stopped.asked == [] and not task.resume and task.status == "waiting"


def test_a_file_that_is_already_waiting_is_not_asked(stopped):
    stopped.app.add()
    stopped.app.add()
    assert len(stopped.asked) == 1 and len(stopped.app.queue) == 1


def test_one_question_for_many_files(monkeypatch):
    asked = []
    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **kw: asked.append(a[1]) or True)
    tasks = [TranscriptionTask(f"talk {n}.wav") for n in range(12)]
    for task in tasks:
        task.saved_part = "a" * 32, None, ""
    host = SimpleNamespace(_same_job_active=lambda task: False)
    desktop._offer_saved_parts(host, tasks)
    text, = asked
    assert text.count("talk") == 10 and text.endswith("…") and all(task.resume for task in tasks)


@pytest.mark.parametrize("same_run", [True, False])
def test_words_saved_after_the_question_are_used_too(stopped, monkeypatch, same_run):
    """A cancelled job saves its last words when it ends, which can be after the file was added again."""
    from tests.core.test_task_settings import _service_with

    stopped.app.add()
    task, = stopped.app.queue
    later = TranscriptionTask(str(stopped.audio))
    if same_run:
        later.run_id = stopped.saved["owner_run_id"]
    segments = [{"start": 0.0, "end": 1.0, "text": "first words"}, {"start": 1.0, "end": 1.4, "text": "more"}]
    cp.checkpoint_path(str(stopped.audio)).unlink()
    tr._write_periodic_checkpoint(later, segments, 1.4, "en", 0.9, None)
    newest = cp.recovery_header(str(stopped.audio))
    assert newest["resume_id"] != stopped.saved["resume_id"]
    service, _worker, sent = _service_with(stopped.app.app_config, [task], monkeypatch)
    service.dispatch_waiting()
    command, = sent
    assert command["resume_from_checkpoint"] == (newest if same_run else stopped.saved)["resume_id"]
