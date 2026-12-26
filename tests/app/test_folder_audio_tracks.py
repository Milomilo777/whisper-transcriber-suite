"""A folder scan must not silently replace an audio track decision."""
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.dialogs import media_audio as picker
from app.services.transcription_service import transcribe_command
from core import media_audio
from core.media_audio import AudioTrack, check_added_files
from core.paths import bundled_binary
from core.task import TranscriptionTask, task_run_options
from tests.timing import HANG_TIMEOUT


@pytest.fixture
def host(run_batch_checks_inline):
    app = run_batch_checks_inline(SimpleNamespace(
        app_config={"output_formats": ["txt"]}, queue=[], download_queue=[], pb={}, nb=Mock(),
        t2=object(), log=Mock(), refresh=Mock(), _ensure_transcribe_ready=lambda: True,
        _selected_transcribe_language=lambda: "en",
    ))
    app._bulk_enqueue = App._bulk_enqueue.__get__(app)
    app._same_job_active = App._same_job_active.__get__(app)
    return app


def test_drop_queues_the_selected_soundtrack_of_a_real_recording(tmp_path, host, monkeypatch):
    source = tmp_path / "گفت‌وگو 中文.mkv"
    clip = Path(__file__).resolve().parents[2] / "assets" / "sample_clip.mp3"
    try:
        subprocess.run(
            [bundled_binary("ffmpeg"), "-nostdin", "-v", "error",
             "-f", "lavfi", "-i", "sine=duration=2", "-i", str(clip),
             "-map", "0:a", "-map", "1:a", "-disposition:a:0", "default",
             "-disposition:a:1", "0", "-metadata:s:a:1", "title=Speech",
             "-c:a", "pcm_s16le", "-ar", "16000", str(source)],
            capture_output=True, check=True, timeout=HANG_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        pytest.skip("ffmpeg is not available")
    monkeypatch.setattr(media_audio, "check_added_files", check_added_files)
    probe = media_audio._probe
    calls = Mock(side_effect=lambda path, timeout: probe(path, HANG_TIMEOUT))
    monkeypatch.setattr(media_audio, "_probe", calls)
    choose = Mock(return_value=1)
    monkeypatch.setattr(picker, "choose_audio_track", choose)
    (tmp_path / "second.mp3").write_bytes(clip.read_bytes())
    App.open_paths(host, [str(tmp_path)])
    assert len(host.queue) == 2
    task, = [t for t in host.queue if t.file_path == str(source)]
    assert task.file_path == str(source)
    tracks = task.audio_check[1]
    assert len(tracks) == 2 and tracks[0].default and tracks[1].title == "Speech"
    choose.assert_called_once_with(host, source.name, tracks)
    assert calls.call_count == 2 and len({call.args[0] for call in calls.call_args_list}) == 2
    assert transcribe_command(task)["audio_track"] == task_run_options(task)["audio_track"] == 1


def _checked(name, count=2):
    task = TranscriptionTask(name)
    task.from_folder = True
    task.audio_check = ("ok", [AudioTrack(i, "", "", 1, i == 0) for i in range(count)])
    return task


def test_folder_prompts_only_for_multiple_tracks_and_skips_only_the_cancelled_file(host, monkeypatch):
    tasks = [_checked("درس‌یک.mkv"), _checked("درس‌دو.wav", 1), _checked("课.mkv"), _checked("bài.mkv")]
    tasks[2].audio_check[1][1] = AudioTrack(1, "zh", "", 1, False)
    choices = iter((None, 1, 0))
    asked = []

    def choose(app, name, tracks):
        assert app.queue == []
        asked.append(name)
        return next(choices)

    monkeypatch.setattr(picker, "choose_audio_track", choose)
    host._enqueue_checked_batch(tasks)
    assert asked == ["درس‌یک.mkv", "课.mkv", "bài.mkv"]
    assert host.queue == tasks[1:]
    assert [task.audio_track for task in host.queue] == [None, 1, 0]


@pytest.mark.parametrize("change", ["close", "model", "language"])
def test_track_choice_checks_the_model_again_and_preserves_the_submitted_language(
    host, monkeypatch, tmp_path, change,
):
    path = tmp_path / "ภาษาไทย.mkv"
    path.write_bytes(b"media")
    (tmp_path / "second.wav").write_bytes(b"audio")
    monkeypatch.setattr(media_audio, "check_added_files", check_added_files)
    monkeypatch.setattr(media_audio, "_probe", lambda name, *args: {"streams": [{}, {}] if str(name) == str(path) else [{}]})
    pending = []
    host._run_input_check = lambda work, done: pending.append((work, done))

    def choose(app, name, tracks):
        if change == "close":
            app._closing = True
        elif change == "model":
            app.app_config["whisper_model"] = "tiny"
        return 1

    monkeypatch.setattr(picker, "choose_audio_track", choose)
    App.open_paths(host, [str(tmp_path)])
    host._selected_transcribe_language = lambda: "fa"
    while pending:
        work, done = pending.pop(0)
        done(work())
    if change == "language":
        assert len(host.queue) == 2
        task, = [t for t in host.queue if t.file_path == str(path)]
        assert (task.language, task.audio_track) == ("en", 1)
    else:
        assert not host.queue


@pytest.mark.parametrize("choice", [1, None])
def test_shared_soundtrack(host, monkeypatch, choice):
    first, second, single = _checked("دو‌تا.mkv"), _checked("中文.mkv"), _checked("صوت.wav", 1)
    choose = Mock(return_value=choice)
    monkeypatch.setattr(picker, "choose_audio_track", choose)
    host._enqueue_checked_batch([first, single, second])
    choose.assert_called_once()
    assert "2" in choose.call_args.args[1]
    assert host.queue == ([first, single, second] if choice else [single])
    assert first.audio_track == second.audio_track == choice
    assert single.audio_track is None


@pytest.mark.parametrize("folder", [False, True])
def test_separate_soundtracks(host, monkeypatch, folder):
    tasks = [_checked("دو‌تا.mkv"), _checked("中文.mkv")]
    if folder:
        tasks[1].audio_check[1][1] = AudioTrack(1, "zh", "", 1, False)
    else:
        for task in tasks:
            task.from_folder = False
    choose = Mock(side_effect=[0, 1])
    monkeypatch.setattr(picker, "choose_audio_track", choose)
    host._enqueue_checked_batch(tasks)
    assert [t.audio_track for t in host.queue] == [0, 1]
