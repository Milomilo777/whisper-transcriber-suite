"""Quick start offers spoken languages, while the downloader also knows other captions."""
from types import SimpleNamespace

from app.app import App
from app.dialogs import quick_start
from app.domain.languages import SUBTITLE_LANGUAGES, WHISPER_LANGUAGES, transcribe_language_names
from core import transcriber
from core.task import TranscriptionTask


def test_quick_start_named_languages_do_not_silently_become_auto():
    dropped = []
    for label, code in quick_start.language_options():
        if not code:
            continue
        # Follow Finish into the Transcribe picker and the default Whisper call.
        choice = quick_start.QuickStartChoice(code, "fast", "downloads", ram_gb=16.0)
        if choice.language_model is not None:
            continue
        name = quick_start.language_name_for(choice.language)
        app = SimpleNamespace(transcribe_lang_var=SimpleNamespace(get=lambda name=name: name))
        task = TranscriptionTask("interview.wav")
        task.language = App._selected_transcribe_language(app)
        if transcriber._build_transcribe_kwargs(task).get("language") != code:
            dropped.append((label, code))
    assert not dropped, f"Explicit choices decoded as Auto: {dropped}"


def test_spoken_choices_keep_aliases_without_removing_downloads_or_cloud_choices():
    options = dict(quick_start.language_options())
    assert options["Hebrew"] == "he" and options["Javanese"] == "jw"
    assert quick_start.language_name_for("iw") == "Hebrew"
    assert quick_start.language_name_for("jv") == "Javanese"
    assert "Zulu" not in options
    assert dict(SUBTITLE_LANGUAGES)["Zulu"] == "zu"
    assert "Zulu" in transcribe_language_names("cloud_stt")
    for engine in ("faster_whisper", "whisper_cpp", "mlx_whisper", None):
        assert transcribe_language_names(engine) == list(WHISPER_LANGUAGES)
        assert "Zulu" not in transcribe_language_names(engine)
