"""Exercise Windows embed builder directory handling without building or deleting."""

import os
from pathlib import Path
import re

import pytest

from tests.test_installer_embed_script import _run_batch


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows batch builder")
SCRIPT = Path(__file__).resolve().parents[1] / "build_embed_installer.bat"


def _probe(tmp_path, body):
    assert not re.search(r"\b(?:rmdir|rd|del|erase|python)\b", body, re.I)
    script = tmp_path / "probe.bat"
    script.write_text(
        '@echo off\nsetlocal DisableDelayedExpansion\nset "BUILD=%~dp0embed_build"\n'
        + body + "\nexit /b 0\n", encoding="utf-8",
    )
    return _run_batch(script, cwd=tmp_path)


def test_failed_pushd_stops_before_relative_pruning(tmp_path):
    source = SCRIPT.read_text(encoding="utf-8")
    start = source.index(r'pushd "%BUILD%\Lib\site-packages"')
    end = source.index("\npopd", start)
    body = re.sub(r'(?i)rmdir /s /q ', 'echo WOULD-REMOVE ', source[start:end])
    (tmp_path / "torch-project").mkdir()
    result = _probe(tmp_path, body)
    assert "WOULD-REMOVE" not in result.stdout, result.stdout
    assert result.returncode != 0


def test_surviving_build_directory_blocks_rebuild(tmp_path):
    source = SCRIPT.read_text(encoding="utf-8")
    start = source.index('if exist "%BUILD%" rmdir')
    end = source.index("echo [embed] downloading", start)
    body = source[start:end].replace(
        'rmdir /S /Q "%BUILD%"', '"%ComSpec%" /d /c exit 1',
    )
    old = tmp_path / "embed_build"
    old.mkdir()
    (old / "obsolete.py").touch()
    result = _probe(tmp_path, body + "\necho WOULD-DOWNLOAD")
    assert "WOULD-DOWNLOAD" not in result.stdout
    assert result.returncode != 0
