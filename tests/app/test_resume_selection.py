"""Model waits preserve the selected rows across asynchronous file checks."""
from unittest.mock import Mock

from app.app import App
from core.media_audio import repair_identity
from core.task import TranscriptionTask
from tests.app.test_first_model import window


def test_resume_selected_waits_after_restart(tmp_path):
    app = window(tmp_path)
    tasks = []
    for name in ("درس‌یک", "二", "ثلاثة"):
        path = tmp_path / (name + ".wav")
        path.write_bytes(b"recording")
        task = TranscriptionTask(str(path))
        task.source_identity = repair_identity(path)
        tasks.append(task)
    App._wait_for_model(app, tasks)
    app.history.close()
    app = window(tmp_path)
    try:
        app.history.mark_interrupted()
        App._restore_model_waits(app)
        assert len(app.queue) == 3
        pending = []
        app._model_bytes_present = lambda: True
        app._run_input_check = lambda work, done: pending.append((work, done))
        app._selected_tasks = lambda: app.queue[:2]
        app._resumable_tasks = lambda tasks: []
        app.resume = App.resume.__get__(app)
        app._update_queue_action_bar = Mock()
        App._action_bar_resume(app)
        (work, done), = pending
        done(work())
        assert [t.status for t in app.queue] == ["waiting", "waiting", "paused"]
        app._ensure_transcribe_ready.assert_called_once()
    finally:
        app.history.close()

def test_mixed_sample_and_model_waits(tmp_path, monkeypatch):
    app = window(tmp_path)
    try:
        for name, sample in [("中文", True), ("เสียง", False)]:
            path = tmp_path / (name + ".wav")
            path.write_bytes(b"recording")
            task = TranscriptionTask(str(path))
            task.source_identity = repair_identity(path)
            App._wait_for_model(app, [task], sample=sample)
        pending = []
        app._model_bytes_present = lambda: True
        monkeypatch.setattr("core.live_model.is_downloaded", lambda cfg: True)
        app._run_input_check = lambda work, done: pending.append((work, done))
        app._selected_tasks = lambda: app.queue
        app._resumable_tasks = lambda tasks: []
        app.resume = App.resume.__get__(app)
        app._update_queue_action_bar = Mock()
        App._action_bar_resume(app)
        while pending:
            work, done = pending.pop(0)
            done(work())
        assert [t.status for t in app.queue] == ["waiting", "waiting"]
    finally:
        app.history.close()


def test_changed_selection_does_not_block_other_valid_model_waits(tmp_path):
    app = window(tmp_path)
    try:
        tasks = []
        for name in ("موج‌اول", "语音"):
            path = tmp_path / (name + ".wav")
            path.write_bytes(b"recording")
            task = TranscriptionTask(str(path))
            task.source_identity = repair_identity(path)
            tasks.append(task)
        App._wait_for_model(app, tasks)
        app._model_bytes_present = lambda: True
        path.write_bytes(b"another recording")
        App._continue_model_waits(app, tasks)
        assert [t.status for t in tasks] == ["waiting", "paused"]
        assert app.status_var.set.call_args.args[0] == "The selected file changed. Choose it again."
    finally:
        app.history.close()
