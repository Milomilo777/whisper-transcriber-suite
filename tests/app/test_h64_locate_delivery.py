"""Locate can receive an obsolete success after the last background check."""

from unittest.mock import Mock
import pytest

from app import app as main
from core import media_audio
from core.task import TranscriptionTask


@pytest.mark.parametrize("restore", [False, True])
def test_locate_accepts_case_rename_until_original_returns(tmp_path, monkeypatch, restore):
    from core import paths

    old = tmp_path / "Record.wav"
    chosen = tmp_path / "record.wav"
    chosen.write_bytes(b"chosen")
    original = TranscriptionTask(str(old))
    original.status = "error"
    app = main.App.__new__(main.App)
    app._closing = False
    app.queue = [original]
    app._run_input_check = lambda work, done: done(work())
    app._confirm_and_start_relocated_task = Mock()
    monkeypatch.setattr(paths, "path_key", lambda path: str(path).lower())
    monkeypatch.setattr(main.filedialog, "askopenfilename", lambda **kw: str(chosen))
    missing = [True]
    monkeypatch.setattr(main, "missing_input_file", lambda path: missing[0])

    def probe(*args):
        if restore:
            old.touch()
            missing[0] = False
        return "ok", 42.0

    monkeypatch.setattr(media_audio, "probe_replacement_audio", probe)
    app._locate_task_file(original)
    result = app._confirm_and_start_relocated_task.call_args.args[2]
    assert result == ("restored" if restore else media_audio.repair_identity(chosen))


@pytest.mark.parametrize("when", ["delivery", "waiting"])
def test_locate_rejects_replacement_before_last_callback(tmp_path, monkeypatch, when):
    original = TranscriptionTask(str(tmp_path / "missing.wav"))
    original.status = "error"
    chosen = tmp_path / "meeting.wav"
    chosen.write_bytes(b"confirmed recording")
    other = tmp_path / "incoming.wav"
    other.write_bytes(b"different recording with the wrong contents")
    app = main.App.__new__(main.App)
    app._closing = False
    app.app_config = {"output_formats": ["txt"], "auto_chapters_enabled": False}
    app.queue = [original]
    app.refresh = Mock()
    app._ensure_transcribe_ready = Mock(return_value=True)
    monkeypatch.setattr(main.filedialog, "askopenfilename", lambda **kw: str(chosen))
    monkeypatch.setattr(main.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(main, "show_error", Mock())
    monkeypatch.setattr(media_audio, "_probe", lambda *args: {
        "streams": [{}], "format": {"duration": "61"},
    })
    posted = []

    def check(work, done):
        result = work()
        posted.append(lambda: done(result))

    app._run_input_check = check
    app._locate_task_file(original)
    posted.pop(0)()  # show the successful probe and confirm
    posted.pop(0)()  # finish preflight, load the model and perform the last stat
    app._ensure_transcribe_ready.assert_called_once()
    assert len(posted) == 1 and app.queue == [original]
    if when == "delivery":
        other.replace(chosen)
    posted.pop(0)()  # deliver the old result on the main thread

    if when == "delivery":
        assert app.queue == [original], "Locate accepted a recording that was never confirmed"
    else:
        _, waiting = app.queue
        assert waiting.source_identity == media_audio.repair_identity(chosen)
        other.replace(chosen)
        assert not main.source_unchanged(waiting)
