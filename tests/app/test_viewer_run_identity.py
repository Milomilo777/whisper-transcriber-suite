"""Viewer operations must stay attached to the selected run."""
import os
from types import SimpleNamespace

import pytest

from app import app as app_module
from app.dialogs import transcript_viewer as tv
from app.services.transcription_service import transcribe_command
from core.history import HistoryDB
from core.presets import PresetStore
from core.task import TranscriptionTask, task_run_options
from core.writers import json_writer


@pytest.mark.parametrize("in_queue", [True, False], ids=["queue", "history"])
def test_transcribe_again_keeps_the_compared_clip(tmp_path, monkeypatch, in_queue):
    media = tmp_path / "meeting.mkv"
    media.touch()
    path = tmp_path / "meeting (1).json"
    original = TranscriptionTask(str(media))
    original.status = "finished"
    original.clip_start, original.clip_end = 60.0, 90.0
    original.audio_track = 1
    original.output_paths = [str(path)]
    cues = [{"start": 62, "end": 65, "text": "First sentence.", "audio_track": 1}]
    path.write_text(json_writer.write(cues), encoding="utf-8")

    app = app_module.App.__new__(app_module.App)
    app.app_config = {}
    app.queue = [original] if in_queue else []
    app._confirm_english_only_model = lambda **kw: True
    app._ensure_transcribe_ready = lambda: True
    app._selected_transcribe_language = lambda: None
    app.refresh = lambda: None
    app.show_task_in_queue = lambda task: None
    monkeypatch.setattr(PresetStore, "load", lambda store: {})
    monkeypatch.setattr(tv, "ComparisonPresetDialog", lambda *args: SimpleNamespace(result=0))
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.master = app
    viewer.json_path = str(path)
    viewer._comparison_media_path = str(media)
    viewer._comparison_repair_path = None
    viewer._load_segments()
    with HistoryDB(tmp_path / "history.db") as history:
        app.history = history
        row = history.insert_transcription(str(media), run_options=task_run_options(original))
        history.finish_transcription(row, "finished", output_paths=original.output_paths)
        viewer._transcribe_again()

    rerun = app.queue[-1]
    assert rerun.comparison_source == str(path)
    command = transcribe_command(rerun)
    assert command["audio_track"] == 1
    assert (command["clip_start"], command["clip_end"]) == (60.0, 90.0)


@pytest.mark.parametrize("start,end", [(0, 45), (None, 15), (60, None)])
def test_comparison_checks_clip_identity_before_duplicate_detection(tmp_path, monkeypatch, start, end):
    media = tmp_path / "meeting.wav"
    media.touch()
    path = tmp_path / "meeting (1).json"
    path.write_bytes(b"[]")
    app = app_module.App.__new__(app_module.App)
    app.app_config = {}
    original = TranscriptionTask(str(media))
    original.status = "finished"
    original.output_paths = [str(path)]
    original.clip_start, original.clip_end = start, end
    app.queue = [original, TranscriptionTask(str(media))]  # pending whole recording
    app.history = None
    app._confirm_english_only_model = lambda **kw: True
    app._ensure_transcribe_ready = lambda: True
    app._selected_transcribe_language = lambda: None
    app.refresh = lambda: None
    app.show_task_in_queue = lambda task: None
    monkeypatch.setattr(app_module, "show_error", lambda *args, **kw: None)
    assert app.queue_transcript_comparison(str(media), str(path), {})
    task = app.queue[-1]
    assert (task.clip_start, task.clip_end) == (start, end)
    assert not app.queue_transcript_comparison(str(media), str(path), {})
    assert len(app.queue) == 3


def test_imported_row_and_old_queue_cannot_expand_a_newer_clip(tmp_path, monkeypatch):
    media, transcript = tmp_path / "talk.wav", tmp_path / "talk.json"
    media.touch()
    transcript.write_text("[]")
    original = TranscriptionTask(str(media))
    original.status, original.output_paths = "finished", [str(transcript)]
    app = SimpleNamespace(
        app_config={}, queue=[original], _same_job_active=lambda task: False,
        _confirm_english_only_model=lambda **kw: True, _ensure_transcribe_ready=lambda: True,
        _selected_transcribe_language=lambda: "fr", _selected_language_pair=lambda: (("fr", "de"), ""),
        mixed_lang_var=True, refresh=lambda: None, show_task_in_queue=lambda task: None,
    )
    with HistoryDB(tmp_path / "history.db") as history:
        app.history = history
        recent = history.insert_transcription(str(media), started_at=300,
                                              run_options={"clip_start": 30, "clip_end": 50, "audio_track": 1})
        history.finish_transcription(recent, "finished", [str(transcript)])
        old = history.insert_transcription(str(media), started_at=100)
        history.finish_transcription(old, "finished", [str(transcript)])
        original.history_id = old
        with history._txn() as conn:
            conn.execute("UPDATE transcriptions SET finished_at=200 WHERE id=?", (old,))
        assert app_module.App.comparison_audio_track(app, str(media), str(transcript)) == 1
        assert app_module.App.queue_transcript_comparison(app, str(media), str(transcript), {})
    task = app.queue[-1]
    assert (task.clip_start, task.clip_end, task.audio_track) == (30, 50, 1)
    assert task.languages == ("fr", "de") and task.language is None


def test_duplicate_clip_checks_identity_track_and_zero_start(tmp_path):
    media, alias = tmp_path / "talk.wav", tmp_path / "alias.wav"
    media.touch()
    os.link(media, alias)
    first, other = TranscriptionTask(str(media)), TranscriptionTask(str(alias))
    first.clip_end = other.clip_end = 15
    other.clip_start = 0
    app = SimpleNamespace(queue=[first])
    assert app_module.App._same_job_active(app, other)
    other.audio_track = 2
    assert not app_module.App._same_job_active(app, other)


def test_comparison_never_borrows_a_sibling_run_or_superseded_clip(tmp_path):
    media = str(tmp_path / "meeting.wav")
    path = str(tmp_path / "meeting.json")
    with HistoryDB(tmp_path / "history.db") as history:
        for source, output, start in [(media, path, 15), (media, path, None),
                                      (media, path + ".other", 30), (media + ".other", path, 45)]:
            row = history.insert_transcription(source, run_options={"clip_start": start} if start else {})
            history.finish_transcription(row, "finished", output_paths=[output])
        assert history.run_options_for_transcript(media, path) == {}


def test_newer_alias_of_the_same_recording_supersedes_old_clip_and_track(tmp_path):
    media = tmp_path / "meeting.wav"
    media.touch()
    alias = os.path.join(str(tmp_path), ".", media.name)
    path = str(tmp_path / "meeting.json")
    with HistoryDB(tmp_path / "history.db") as history:
        old = history.insert_transcription(str(media), run_options={"clip_start": 15, "audio_track": 1})
        history.finish_transcription(old, "finished", output_paths=[path])
        latest = history.insert_transcription(alias)
        history.finish_transcription(latest, "finished", output_paths=[path])
        assert history.run_options_for_transcript(str(media), path) == {}
        assert history.audio_track_for_transcript(str(media), path) is None


@pytest.mark.parametrize("bad", [{"clip_end": "30"}, {"clip_start": 60, "clip_end": 50}])
def test_invalid_saved_clip_does_not_trigger_a_longer_comparison(tmp_path, monkeypatch, bad):
    media = tmp_path / "meeting.mkv"
    media.touch()
    path = str(tmp_path / "meeting.json")
    notices = []
    monkeypatch.setattr(app_module, "show_error", lambda *args, **kw: notices.append(args))
    with HistoryDB(tmp_path / "history.db") as history:
        row = history.insert_transcription(str(media), run_options=bad)
        history.finish_transcription(row, "finished", output_paths=[path])
        app = SimpleNamespace(app_config={}, history=history, queue=[])
        assert not app_module.App.queue_transcript_comparison(app, str(media), path, {})
        assert not app.queue and notices
