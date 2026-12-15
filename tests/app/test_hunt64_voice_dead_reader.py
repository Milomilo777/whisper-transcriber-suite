"""A live process with no reader cannot serve another request."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import voice_clone_service as service
from app.widgets import voice_clone_tab as tab


def test_retry_replaces_worker_whose_reader_has_exited(monkeypatch):
    class BrokenOutput:
        def __iter__(self):
            raise OSError("The voice output pipe could not be read")

    old = service.VoiceCloneWorker("gui.py")
    old._process = SimpleNamespace(stdout=BrokenOutput(), poll=lambda: None, stdin=None,
                                   wait=lambda timeout: 0)
    old._read_loop()
    assert old._dead.is_set()
    assert not old.is_running()
    old._process.wait = Mock(return_value=0)
    wait = old._process.wait
    app = SimpleNamespace(vc_worker=old, entry_file="gui.py", log_threadsafe=Mock())
    replacement = Mock()
    replacement.generate.return_value = {"output_path": "new.wav"}
    monkeypatch.setattr(service, "VoiceCloneWorker", lambda *args, **kwargs: replacement)
    tab._ensure_worker(app)
    result = app.vc_worker.generate("New request.", [], "new.wav", consent_accepted=False)
    assert result["output_path"] == "new.wav"
    replacement.start.assert_called_once()
    wait.assert_called_once()
