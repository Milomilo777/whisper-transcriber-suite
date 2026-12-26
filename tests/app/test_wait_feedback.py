"""A model decision that leaves the queue empty still gives feedback."""
import pytest

from app.app import App
from core.task import TranscriptionTask
from tests.app.test_first_model import window


@pytest.mark.parametrize("running,closing,expected", [
    (True, False, "please wait"), (False, False, "model is required"), (True, True, ""),
])
def test_missing_model_feedback(tmp_path, running, closing, expected):
    app = window(tmp_path)
    try:
        app.model_setup_running = running
        app._closing = closing
        app._ask_model_download.return_value = False
        App._wait_for_model(app, [TranscriptionTask("می‌خواهم.wav")])
        assert not app.queue
        assert app._ask_model_download.call_count == int(not running)
        if expected:
            line = app.log.call_args.args[0]
            assert expected in line and line.person
        else:
            app.log.assert_not_called()
    finally:
        app.history.close()
