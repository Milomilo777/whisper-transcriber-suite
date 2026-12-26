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


@pytest.mark.parametrize("selected", ["alias", "clip", "later"])
def test_saved_model_waits_do_not_duplicate_physical_recordings(tmp_path, selected):
    from core.history import HistoryDB
    from core.task import task_run_options

    path = tmp_path / "می‌گویم.wav"
    path.touch()
    alias = tmp_path / "录音.wav"
    alias.hardlink_to(path)
    original, other = TranscriptionTask(str(path)), TranscriptionTask(str(alias))
    if selected == "clip":
        other.clip_end = 2.
    tasks = [original] if selected == "later" else [original, other]
    with HistoryDB(tmp_path / "history.db") as history:
        history.record_waiting_batch([(t.file_path, "", "transcribe", task_run_options(t, dispatched=True))
                                      for t in tasks], waiting_model="small")
        pending = []
        app = SimpleNamespace(history=history, queue=[], refresh=Mock(), nb=Mock(), t2=2,
                              _run_input_check=lambda work, done: pending.append((work, done)))
        App._restore_model_waits(app)
        while pending:
            work, done = pending.pop(0)
            result = work()
            if selected == "later" and not app.queue:
                app.queue.append(other)
            done(result)
        assert len(app.queue) == (2 if selected == "clip" else 1)
        assert len(history.model_waits()) == len(tasks)


@pytest.mark.parametrize("case", ["alias", "range", "late", "changed"])
def test_model_wait_uses_folder_index(tmp_path, case):
    from tests.app.test_first_model import window

    media, alias = tmp_path / "درس‌ها.wav", tmp_path / "课程.wav"
    media.touch()
    alias.hardlink_to(media)
    original, other = TranscriptionTask(str(media)), TranscriptionTask(str(alias))
    if case == "range":
        other.clip_end = 2.
    for task in (original, other):
        task.folder_source_key = source_key(task.file_path)
        task.from_folder = True
    app = window(tmp_path)
    checks = []
    app._run_input_check = lambda work, done: checks.append((work, done))
    app._same_job_active = Mock(return_value=False)
    try:
        if case in ("late", "changed"):
            other.folder_source_key = None
            app.queue.append(other)
        App._wait_for_model(app, [original] if app.queue else [original, other])
        while checks:
            work, done = checks.pop(0)
            if case == "changed":
                app.app_config["whisper_model"] = "medium"
            done(work())
        app._same_job_active.assert_not_called()
        app._ask_model_download.assert_called_once()
        assert len(app.history.model_waits()) == {"range": 2, "alias": 1}.get(case, 0)
        assert app.queue == ([original, other] if case == "range" else
                             [original] if case == "alias" else [other])
    finally:
        app.history.close()
