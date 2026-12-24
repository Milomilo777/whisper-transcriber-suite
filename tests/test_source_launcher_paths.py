"""Run the Bash launcher generators without installing anything or starting Tk."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_linux_update import _bash, _shell_path, _write_script


def _generator(installer: str, function: str) -> str:
    """The part of the installer that writes a launcher; on Linux the scripts share one file for it."""
    script = (Path(__file__).resolve().parents[1] / "platform" / installer).read_text(encoding="utf-8")
    return f"{script}\n{function}\n" if installer == "linux/launchers.sh" else script


@pytest.mark.parametrize("checkout", ["Studio space", "Studio $5", "Studio's $HOME (live)"])
@pytest.mark.parametrize("installer", ["linux/launchers.sh", "macos/install.command"])
def test_cli_launcher_preserves_checkout_name(tmp_path, installer, checkout):
    script = _generator(installer, "write_cli_launcher")
    if installer.startswith("macos/"):
        # Only generate the headless launcher. Both desktop launchers embed
        # the checkout and interpreter paths in the same way.
        start = script.index("# Headless CLI")
        script = script[start:script.index('\nsay "', start)]
    root = tmp_path / checkout
    python = root / ".venv/bin/python"
    _write_script(python, '#!/bin/bash\nprintf "%s\\n" "$@"\n')
    bin_local = tmp_path / ".local/bin"
    bin_local.mkdir(parents=True)
    generator = tmp_path / "generate.sh"
    _write_script(generator, script)
    env = dict(os.environ, BASH_ENV="", ENV="", HOME=_shell_path(tmp_path), REPO_ROOT=_shell_path(root),
               VENV=_shell_path(root / ".venv"), BIN_LOCAL=_shell_path(bin_local))

    def run(path, *args):
        return subprocess.run(
            [_bash(), "--noprofile", "--norc", _shell_path(path), *args],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=10,
        )

    generated = run(generator)
    assert generated.returncode == 0, generated.stderr
    env.pop("REPO_ROOT")
    env.pop("VENV")
    result = run(bin_local / "whisper-transcribe", "interview 1.wav")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [_shell_path(root / "gui.py"), "transcribe", "interview 1.wav"]


@pytest.mark.parametrize("installer", ["linux/launchers.sh", "macos/install.command"])
def test_desktop_launcher_preserves_checkout_and_runtime_path(tmp_path, installer):
    script = _generator(installer, "write_gui_launcher")
    mac = installer.startswith("macos/")
    if mac:
        last = 'chmod +x "$APP/Contents/MacOS/whisper-transcriber-suite"'
        end = script.index(last)
        script = script[script.rindex("\n{\n", 0, end):end + len(last)]
    generator = tmp_path / "generate.sh"
    _write_script(generator, script)
    root = tmp_path / "Studio's $5"
    venv = root / ".venv"
    _write_script(venv / "bin/python", '#!/bin/bash\nprintf "%s\\n" "$@" "$PATH"\n')
    launchers = tmp_path / "Contents/MacOS" if mac else tmp_path / ".local/bin"
    launchers.mkdir(parents=True)
    env = dict(os.environ, BASH_ENV="", ENV="", HOME=_shell_path(tmp_path), REPO_ROOT=_shell_path(root),
               VENV=_shell_path(venv), APP=_shell_path(tmp_path))
    command = [_bash(), "--noprofile", "--norc"]
    subprocess.run([*command, _shell_path(generator)], env=env, check=True, timeout=10,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    env.pop("REPO_ROOT")
    env.pop("VENV")
    launcher = launchers / "whisper-transcriber-suite"
    args = [] if mac else ["interview $5.wav"]
    result = subprocess.run([*command, _shell_path(launcher), *args], env=env, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            capture_output=True, text=True, encoding="utf-8", timeout=10)
    *received, path = result.stdout.splitlines()
    assert received == [_shell_path(root / "gui.py"), *args]
    assert path.startswith(f"{_shell_path(root)}/bin:{_shell_path(venv)}/bin:")
