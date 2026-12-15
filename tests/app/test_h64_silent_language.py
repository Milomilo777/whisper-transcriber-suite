"""Two no-speech CLI results must not influence later language detection."""

import gui
from core import config, history, language_prior, transcriber
from core.task import TranscriptionTask


def test_cli_silence_does_not_vote_in_the_next_auto_detection(tmp_path, monkeypatch):
    db = history.HistoryDB
    path = tmp_path / "history.db"
    monkeypatch.setattr(history, "HistoryDB", lambda: db(path))
    monkeypatch.setattr(config, "load_config", lambda: {"output_formats": ["srt"]})
    monkeypatch.setattr(transcriber, "config", {})
    monkeypatch.setattr(transcriber, "load_existing_model", lambda callback: True)

    def silence(task, *args, **kw):
        task.detected_language = "cy"
        transcriber._note_no_speech(task, [], None)
        result = tmp_path / (task.detected_language + str(len(files)) + ".srt")
        result.touch()
        task.output_paths = [str(result)]
        files.append(result)

    files = []
    monkeypatch.setattr(transcriber, "transcribe", silence)
    for name in ("music.wav", "quiet.wav"):
        source = tmp_path / name
        source.touch()
        args = gui._build_argparser().parse_args(["transcribe", str(source)])
        assert gui._cli_transcribe(args) == 0
    assert len(files) == 2
    with db(path) as reopened:
        rows = reopened.list_transcriptions()
        assert len(rows) == 2
        assert all(not row["language"] and "No speech" in row["error"] for row in rows)

    def ambiguous(duration, plausible, *args, **kw):
        return language_prior.choose_language(
            [{"cy": 0.55, "en": 0.45}], plausible,
            verify=lambda code: -0.1 if code == "en" else -2.0,
        )

    monkeypatch.setenv("WTS_UI_LANGUAGE", "en")
    monkeypatch.setattr(language_prior, "detect_with_prior", ambiguous)
    monkeypatch.setattr(transcriber, "get_duration", lambda path: 45.0)
    task = TranscriptionTask(str(tmp_path / "lecture.wav"))
    options = {}
    transcriber._apply_language_prior(task, object(), task.file_path, 45.0, {}, options, None)
    assert options["language"] == "en", "Empty transcripts suppressed audio verification"
