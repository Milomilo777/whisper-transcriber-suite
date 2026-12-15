"""The desktop's local-file gate must allow independent engines to load."""

from unittest.mock import Mock

import pytest

from app.app import App


@pytest.mark.parametrize("engine", ["whisper_cpp", "nvidia_asr"])
def test_local_job_does_not_require_unrelated_whisper_weights(tmp_path, engine):
    app = App.__new__(App)
    app.app_config = {
        "transcribe_backend": engine,
        "whisper_model": "tiny",
        "model": {"name": "faster-whisper-tiny"},
        "model_path": str(tmp_path / "absent"),
        "hub_folder": str(tmp_path),
    }
    app._closing = app.model_setup_running = app.model_ready = False
    app.log = Mock()
    app._ask_model_download = Mock(return_value=False)
    app.transcription_service = Mock()
    app.transcription_service.ensure_worker_ready.return_value = True

    ready = app._ensure_transcribe_ready()

    app._ask_model_download.assert_not_called()
    assert ready
    app.transcription_service.ensure_worker_ready.assert_called_once_with(app)
