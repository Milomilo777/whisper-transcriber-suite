"""A single-language watched job should use the current Transcribe settings."""

from app.app import App
from app.services.transcription_service import transcribe_command
from core.task import TranscriptionTask
from tests.app.test_file_input import _Var, _watch_app


def test_watched_file_uses_selected_language_and_translation(tmp_path):
    ready = []
    app, timer = _watch_app(ready)
    app.app_config = dict(
        transcribe_backend="faster_whisper", whisper_model="small", translate_to_english=True,
        watched_folder=str(tmp_path), watched_folder_enabled=True,
    )
    app.transcribe_lang_var = _Var("French")
    app._selected_transcribe_language = App._selected_transcribe_language.__get__(app)
    app._translate_unsupported_reason = App._translate_unsupported_reason.__get__(app)
    app._apply_task_options = App._apply_task_options.__get__(app)

    path = tmp_path / "talk.wav"
    path.write_bytes(b"media")
    manual = TranscriptionTask(str(path))
    assert app._apply_task_options(manual)
    expected = transcribe_command(manual)
    assert (expected["language"], expected["whisper_task"]) == ("fr", "translate")

    App._enqueue_watched_file(app, str(path))
    timer.run_all()
    ready.pop()()
    watched = transcribe_command(app.queue[0])
    assert (watched["language"], watched["whisper_task"]) == (
        expected["language"], expected["whisper_task"],
    )
