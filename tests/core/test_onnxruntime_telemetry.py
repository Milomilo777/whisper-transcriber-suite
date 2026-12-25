"""ONNX Runtime's own reports to Microsoft stay off in every process of the app."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _python(code: str, **env: str) -> str:
    clean = {name: value for name, value in os.environ.items() if name != "ORT_DISABLE_TELEMETRY"}
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**clean, **env}, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.parametrize("inherited", [{}, {"ORT_DISABLE_TELEMETRY": "0"}])
def test_the_app_package_turns_the_reports_off_before_the_library_loads(inherited: dict[str, str]) -> None:
    code = ("import sys, core, subprocess; assert 'onnxruntime' not in sys.modules; "
            "print(subprocess.check_output([sys.executable, '-c', "
            "'import os; print(os.environ[\"ORT_DISABLE_TELEMETRY\"])'], text=True))")
    assert _python(code, **inherited) == "1"


@pytest.mark.skipif(sys.platform == "win32", reason="the Windows library reports through Windows itself")
def test_a_speech_detection_run_leaves_no_device_id(tmp_path: Path) -> None:
    pytest.importorskip("onnxruntime")
    pytest.importorskip("faster_whisper")
    home = {"HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / ".cache")}
    _python("import core, numpy; from faster_whisper.vad import get_speech_timestamps as run; "
            "run(numpy.zeros(16000, dtype='float32'))", **home)
    assert not [path for path in tmp_path.rglob("*") if "microsoft" in str(path.relative_to(tmp_path)).lower()]
