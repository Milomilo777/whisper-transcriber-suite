"""A macOS source update that cannot finish leaves the working environment as it was."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_linux_update import _bash, _shell_path, _write_script

ROOT = Path(__file__).resolve().parents[2]

# Answers the installer's questions; "-m venv DIR" makes a new fake environment.
PYTHON = """#!/bin/bash
case "$1 $2" in
  "-c "*"raise SystemExit"*) [ "$FAKE_OLD" != 1 ] ;;
  "-c "*version_info*) echo 3.9 ;;
  "-c "*executable*) echo "$0" ;;
  "-c "*TkVersion*) echo 8.6 ;;
  "-m venv")
    mkdir -p "$3/bin"
    printf '#!/bin/bash\\ncase "$*" in *"$PIP_FAIL_ON"*) exit 23 ;; esac\\n' > "$3/bin/python"
    chmod +x "$3/bin/python"
    printf 'export PATH="%s/bin:$PATH"\\ndeactivate() { :; }\\n' "$3" > "$3/bin/activate"
    echo new > "$3/origin" ;;
esac
"""


def _install(tmp_path: Path, *, old_python: bool = False, fail_on: str = "nothing-fails",
             interrupted: bool = False) -> tuple["subprocess.CompletedProcess[str]", Path]:
    source = (ROOT / "platform/macos/install.command").read_text(encoding="utf-8")
    script = tmp_path / "checkout with spaces/platform/macos/install.command"
    root = script.parents[2]
    _write_script(script, "xattr() { :; }\n" + source.partition("# ---- ffmpeg")[0])
    (root / "gui.py").touch()
    (root / "requirements.txt").write_text("faster-whisper\npywhispercpp\n", encoding="utf-8")
    venv = root / ".venv"
    old = root / (".venv.previous" if interrupted else ".venv")
    old.mkdir()
    (old / "origin").write_text("working\n", encoding="utf-8")
    if interrupted:
        venv.mkdir()
        (venv / "origin").write_text("half\n", encoding="utf-8")
    python = tmp_path / "python3"
    _write_script(python, PYTHON)
    env = dict(os.environ, BASH_ENV="", ENV="", HOME=_shell_path(tmp_path), PYTHON=_shell_path(python),
               FAKE_OLD="1" if old_python else "0", PIP_FAIL_ON=fail_on)
    result = subprocess.run(
        [_bash(), "--noprofile", "--norc", _shell_path(script)], env=env, cwd=root,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result, root


def _origin(root: Path) -> str:
    return (root / ".venv/origin").read_text(encoding="utf-8").strip()


def test_an_old_python_is_refused_before_the_environment_is_touched(tmp_path: Path) -> None:
    result, root = _install(tmp_path, old_python=True)
    assert result.returncode == 1
    assert "older than 3.11" in result.stderr
    assert _origin(root) == "working"
    assert not (root / ".venv.previous").exists()


@pytest.mark.parametrize("fail_on", ["--prefer-binary -r", "--upgrade yt-dlp"])
def test_a_failed_update_puts_the_old_environment_back(tmp_path: Path, fail_on: str) -> None:
    result, root = _install(tmp_path, fail_on=fail_on)
    assert result.returncode == 23, result.stderr
    assert _origin(root) == "working"
    assert not (root / ".venv.previous").exists()
    assert "previous environment is back" in result.stderr


def test_a_finished_update_leaves_only_the_new_environment(tmp_path: Path) -> None:
    result, root = _install(tmp_path)
    assert result.returncode == 0, result.stderr
    assert _origin(root) == "new"
    assert sorted(p.name for p in root.glob(".venv*")) == [".venv"]


def test_a_run_after_an_interrupted_one_starts_from_the_working_environment(tmp_path: Path) -> None:
    result, root = _install(tmp_path, fail_on="--prefer-binary -r", interrupted=True)
    assert result.returncode == 23, result.stderr
    assert _origin(root) == "working"
