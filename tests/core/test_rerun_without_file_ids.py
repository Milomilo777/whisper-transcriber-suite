"""Exercise re-runs on a volume returning zero for every file ID."""
import os
import time
from types import SimpleNamespace

import pytest

from app.app import App
from app.services.transcription_service import TranscriptionService
from core import transcriber
from core.history import HistoryDB
from core.paths import same_file
from core.watcher import _is_inside
from core.task import TranscriptionTask


def _hide_ids(monkeypatch, files):
    real_stat = os.stat
    names = {os.path.normcase(str(path)) for path in files}

    def stat(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if not isinstance(path, int) and os.path.normcase(os.fspath(path)) in names:
            fields = {key: getattr(info, key) for key in dir(info) if key.startswith("st_")}
            fields["st_ino"] = 0
            return SimpleNamespace(**fields)
        return info

    monkeypatch.setattr(os, "stat", stat)
    assert all(path.stat().st_ino == 0 for path in files)


@pytest.fixture
def recordings(tmp_path, monkeypatch):
    media = [tmp_path / "first.mkv", tmp_path / "second.mkv"]
    files = media + [path.with_suffix(".json") for path in media]
    for path in files:
        path.write_bytes(b"[]" if path.suffix == ".json" else path.stem.encode())
    _hide_ids(monkeypatch, files)
    return media


def test_crash_recovery_rejects_another_recordings_text(tmp_path, monkeypatch):
    first, second = tmp_path / "clip.wav", tmp_path / "clip.mp3"
    first.write_bytes(b"first recording")
    second.write_bytes(b"second recording")
    _hide_ids(monkeypatch, [first, second])
    service = TranscriptionService(SimpleNamespace(app_config={}))
    task = TranscriptionTask(str(first))
    task.status = "running"
    task.start_time = time.time()
    task.output_formats = ["srt", "json"]
    task._pre_dispatch_outputs = service._snapshot_previous_outputs(task)
    assert task._pre_dispatch_outputs == ()

    # Only the MP3 finished. The WAV worker died before reporting any paths.
    transcriber._write_outputs(
        str(second.with_suffix("")), [{"start": 0.0, "end": 1.0, "text": "MP3 only"}],
        str(second), formats=task.output_formats, template="{base}.{ext}",
    )
    assert not service._are_outputs_complete(task), task.output_paths


def test_bulk_rerun_queues_both_distinct_recordings(recordings):
    tasks = [TranscriptionTask(str(path)) for path in recordings]
    tasks[0].open_when_done = True
    for task in tasks:
        task.status = "finished"
    messages = []
    app = SimpleNamespace(
        queue=tasks.copy(), log=messages.append, refresh=lambda: None,
        transcription_service=SimpleNamespace(ensure_worker_ready=lambda owner: True),
    )
    app._active_dup_in_queue = lambda path: App._active_dup_in_queue(app, path)
    App._bulk_rerun(app, tasks)
    pending = [task.file_path for task in app.queue if task.status == "waiting"]
    assert pending == [str(path) for path in recordings], messages
    assert [task.open_when_done for task in app.queue if task.status == "waiting"] == [True, False]


def test_empty_transcript_rerun_reuses_its_own_audio_track(tmp_path, recordings):
    with HistoryDB(tmp_path / "history.db") as history:
        for track, media in enumerate(recordings):
            row = history.insert_transcription(str(media), run_options={"audio_track": track})
            history.finish_transcription(row, "finished", [str(media.with_suffix(".json"))])
        first = recordings[0]
        assert history.audio_track_for_transcript(str(first), str(first.with_suffix(".json"))) == 0


def test_watcher_rejects_an_unrelated_directory(tmp_path, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _hide_ids(monkeypatch, [first, second])
    assert _is_inside(str(first), str(first / "clip.mp3"))
    assert not _is_inside(str(first), str(second / "clip.mp3"))


def test_unknown_ids_still_protect_against_overwriting_a_possible_alias(recordings):
    first, second = map(str, recordings)
    assert same_file(first, first)
    assert not same_file(first, second)
    assert same_file(first, second, protect_existing=True)


def test_recovery_rejects_a_possible_case_alias(tmp_path, monkeypatch):
    from app.services.transcription_service import _existing_output_indices

    source, other = tmp_path / "Clip.wav", tmp_path / "clip.mp3"
    output = source.with_suffix(".srt")
    for path in (source, other, output):
        path.touch()
    _hide_ids(monkeypatch, [source, other, output])
    stat = os.stat

    def case_insensitive_stat(path, *args, **kwargs):
        if str(path) == str(tmp_path / "Clip.mp3"):
            path = other
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", case_insensitive_stat)
    monkeypatch.setattr(os.path, "realpath", lambda path, **kw: os.path.abspath(path))
    assert _existing_output_indices([str(output)], str(source)) == ([0], {0})
