"""Exercise the Queue opener and actual Remove fillers on translated text."""
import json
from types import SimpleNamespace

from app import app as desktop
from app.dialogs import transcript_viewer as tv
from core.task import TranscriptionTask


def test_queue_translation_cleanup_keeps_english_verb(tmp_path, monkeypatch):
    text = "The machines hum all night."
    source = tmp_path / "talk.wav"
    source.touch()
    output = tmp_path / "talk.en-translated.json"
    output.write_text(json.dumps([{"start": 0, "end": 2, "text": text}]), encoding="utf-8")
    task = TranscriptionTask(str(source))
    task.status = "finished"
    task.output_paths = [str(output)]
    task.language = "fr"
    task.whisper_task = "translate"
    app = SimpleNamespace(
        tree=SimpleNamespace(identify_row=lambda y: "row"),
        row_map={"row": task}, _task_json_output=desktop.App._task_json_output,
    )
    app.open_transcript_viewer_for = desktop.App.open_transcript_viewer_for.__get__(app)
    opened = []

    def open_viewer(master, path, *, language=None, **kwargs):
        assert path == str(output)
        state = SimpleNamespace(
            language=language, segments=json.loads(output.read_text(encoding="utf-8")),
            _dirty=False, _populate_listbox=lambda: None,
        )
        state._apply_edit = tv.TranscriptViewer._apply_edit.__get__(state)
        state._show_edit_revision = tv.TranscriptViewer._show_edit_revision.__get__(state)
        tv.TranscriptViewer._remove_fillers(state)
        opened.append((language, state.segments[0]["text"]))

    monkeypatch.setattr(desktop, "_open_transcript_viewer", open_viewer)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr(tv, "notify", lambda *args, **kwargs: None)
    desktop.App.queue_row_double_click(app, SimpleNamespace(y=1))
    assert opened == [("en", text)]
    assert task.language == "fr"


def test_original_output_keeps_spoken_or_detected_language():
    task = SimpleNamespace(language="fr", detected_language="es")
    assert desktop.task_transcript_language(task) == "fr"
    task.language = ""
    assert desktop.task_transcript_language(task) == "es"
    task.whisper_task = "translate"
    assert desktop.task_transcript_language(task) == "en"
