import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.backends import availability, whisper_cpp as cpp

MESSAGE = "whisper.cpp cannot run on this processor. Use Faster-Whisper."
TRACE = b"Windows fatal exception: code 0xc000001d\r\n\r\nThread 0x774"


@pytest.mark.parametrize("code,trace", [(3, TRACE), (0xc000001d, b""), (-1073741795, b""), (-4, b"")])
def test_processor_probe(monkeypatch, tmp_path, code, trace):
    path = tmp_path / "می‌روم 語.bin"
    path.write_bytes(b"x")
    monkeypatch.setattr(cpp, "user_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(cpp, "DEFAULT_MODEL_SIZE_BYTES", 1)
    monkeypatch.setattr(cpp, "is_available", lambda: True)
    monkeypatch.setattr(cpp, "model_path_for_load", lambda *a: path)
    model = Mock()
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", SimpleNamespace(Model=model))
    run = Mock(return_value=subprocess.CompletedProcess([], code, stderr=trace))
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("platform.processor", lambda: "Ivy Bridge")
    monkeypatch.setattr("importlib.metadata.version", lambda name: "1.5.3")
    backend = cpp.WhisperCppBackend(path)
    assert not backend.load() and backend.get_error() == MESSAGE
    assert not backend.load() and run.call_count == 1
    assert str(path) in run.call_args.args[0]
    assert availability.engine_status("whisper_cpp", {}, deep=True).detail == MESSAGE
    model.assert_not_called()
    monkeypatch.setattr("importlib.metadata.version", lambda name: "1.5.4")
    assert not backend.load() and run.call_count == 2
    monkeypatch.setattr("platform.processor", lambda: "New CPU")
    run.return_value = subprocess.CompletedProcess([], 3, stderr=b"ordinary failure")
    assert not backend.load() and MESSAGE not in backend.get_error()
    model.assert_not_called()
    run.return_value = subprocess.CompletedProcess([], 0, stderr=TRACE)
    assert backend.load() and run.call_count == 4
    model.assert_called_once()
    # The answer is kept, and a slow disk is no reason to refuse the engine.
    assert backend.load() and run.call_count == 4
    monkeypatch.setattr("importlib.metadata.version", lambda name: "1.5.5")
    run.side_effect = subprocess.TimeoutExpired("probe", 120)
    assert backend.load() and run.call_count == 5


def test_probe_opens_model_without_replacing_it(tmp_path, monkeypatch):
    from core import hardware_probe, optional_deps, worker_exit

    path = tmp_path / "模型.bin"
    path.write_bytes(b"model")
    model = Mock()
    monkeypatch.setattr(sys, "argv", ["probe", "cpp-load", str(path)])
    monkeypatch.setattr(worker_exit, "enable_native_trace", Mock())
    monkeypatch.setattr(optional_deps, "activate", Mock())
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", SimpleNamespace(Model=model))
    hardware_probe.worker_main()
    worker_exit.enable_native_trace.assert_called_once()
    model.assert_called_once_with(str(path), print_progress=False)
    assert path.read_bytes() == b"model"
    model.side_effect = RuntimeError()
    with pytest.raises(SystemExit, match="1"):
        hardware_probe.worker_main()


def test_unusable_folder_keeps_its_diagnosis(monkeypatch, tmp_path):
    path = tmp_path / "ggml.bin"
    path.write_bytes(b"x")
    monkeypatch.setattr(cpp, "is_available", lambda: True)
    monkeypatch.setattr(cpp, "DEFAULT_MODEL_SIZE_BYTES", 1)
    monkeypatch.setattr(cpp, "native_path", Mock(side_effect=RuntimeError("cannot use this folder")))
    monkeypatch.setattr(subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 1)))
    backend = cpp.WhisperCppBackend(path)
    assert not backend.load() and "cannot use this folder" in backend.get_error()
    subprocess.run.assert_not_called()
