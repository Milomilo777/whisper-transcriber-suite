"""A late addition may be the same recording under another name."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.services.folder_scan import source_key
from core.task import TranscriptionTask


@pytest.mark.parametrize("different", [False, True])
def test_new_alias_after_destination_check(tmp_path, different):
    path = tmp_path / "درس‌اول.wav"
    path.touch()
    alias = tmp_path / "二.wav"
    alias.hardlink_to(path)
    late = TranscriptionTask(str(alias))
    if different:
        late.clip_end = 4.
    task = TranscriptionTask(str(path))
    task.folder_source_key = source_key(str(path))
    task.from_folder = True
    task.audio_check = ("ok", [])
    checks = []
    app = SimpleNamespace(queue=[], app_config={}, _closing=False, pb={}, nb=Mock(), t2=2,
                          log=Mock(), refresh=Mock(), download_queue=[],
                          _run_input_check=lambda work, done: checks.append((work, done)),
                          _ensure_transcribe_ready=lambda: app.queue.append(late) or True)
    App._enqueue_checked_batch(app, [task])
    while checks:
        work, done = checks.pop(0)
        done(work())
    assert app.queue == ([late, task] if different else [late])
