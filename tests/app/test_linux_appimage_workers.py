"""An AppImage worker reuses the mounted executable and PyInstaller libraries."""

import subprocess
import sys
from unittest.mock import Mock

import pytest

from app.services.live_service import LiveTranscriber, LiveWorkerError
from app.services.transcription_service import TranscriptionService
from tests.core.test_worker_lifecycle_c251b import _app


@pytest.mark.parametrize("live", [True, False], ids=["live", "queue"])
@pytest.mark.parametrize("frozen", [True, False], ids=["appimage", "source"])
def test_linux_worker_launch(monkeypatch, tmp_path, live, frozen):
    mount = tmp_path / ".mount_آزمون‌ یک" / "usr"
    executable = str(mount / "WhisperTranscriberSuite") if frozen else "/usr/bin/python3"
    entry = executable if frozen else str(tmp_path / "gui.py")
    libraries = str(mount / "_internal") if frozen else "/usr/local/lib"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(sys, "executable", executable)
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "测试 file.AppImage"))
    monkeypatch.setenv("LD_LIBRARY_PATH", libraries)
    # Stop at the OS boundary before starting a reader thread or loading a model.
    launch = Mock(side_effect=OSError("test launch"))
    monkeypatch.setattr(subprocess, "Popen", launch)
    if live:
        with pytest.raises(LiveWorkerError, match="test launch"):
            LiveTranscriber(entry).start()
    else:
        with pytest.raises(OSError, match="test launch"):
            TranscriptionService(_app(entry_file=entry)).start_worker()
    assert launch.call_count == 1
    args, kwargs = launch.call_args
    assert args == ([executable, "--worker"] if frozen else
                    [executable, "-u", "-m", "core.worker"],)
    assert kwargs["env"]["LD_LIBRARY_PATH"] == libraries
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["stdin"] == kwargs["stdout"] == subprocess.PIPE
