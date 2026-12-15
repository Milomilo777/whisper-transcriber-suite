"""Run the Bash launcher generators without installing anything or starting Tk."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_linux_update import _bash, _shell_path, _write_script


@pytest.mark.parametrize("checkout", ["Studio space", "Studio $5", "Studio's $HOME (live)"])
@pytest.mark.parametrize("installer", ["linux/install.sh", "macos/install.command"])
def test_cli_launcher_preserves_checkout_name(tmp_path, installer, checkout):
    source = Path(__file__).resolve().parents[1] / "platform" / installer
    script = source.read_text(encoding="utf-8")
    # Only generate the headless launcher. Both desktop launchers embed
    # the checkout and interpreter paths in the same way.
    start = script.index("# Headless CLI")
    end = script.index('\nsay "', start)
    root = tmp_path / checkout
    python = root / ".venv/bin/python"
    _write_script(python, '#!/bin/bash\nprintf "%s\\n" "$@"\n')
    bin_local = tmp_path / "launchers"
    bin_local.mkdir()
    generator = tmp_path / "generate.sh"
    _write_script(generator, script[start:end])
    env = dict(os.environ, BASH_ENV="", ENV="", REPO_ROOT=_shell_path(root),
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


@pytest.mark.parametrize("installer", ["linux/install.sh", "macos/install.command"])
def test_desktop_launcher_preserves_checkout_and_runtime_path(tmp_path, installer):
    source = Path(__file__).resolve().parents[1] / "platform" / installer
    script = source.read_text(encoding="utf-8")
    mac = installer.startswith("macos/")
    dest = "$APP/Contents/MacOS" if mac else "$BIN_LOCAL"
    last = f'chmod +x "{dest}/whisper-transcriber-suite"'
    end = script.index(last)
    start = script.rindex("\n{\n", 0, end)
    generator = tmp_path / "generate.sh"
    _write_script(generator, script[start:end + len(last)])
    root = tmp_path / "Studio's $5"
    venv = root / ".venv"
    _write_script(venv / "bin/python", '#!/bin/bash\nprintf "%s\\n" "$@" "$PATH"\n')
    launchers = tmp_path / "Contents/MacOS" if mac else tmp_path / "launchers"
    launchers.mkdir(parents=True)
    env = dict(os.environ, BASH_ENV="", ENV="", REPO_ROOT=_shell_path(root),
               VENV=_shell_path(venv), BIN_LOCAL=_shell_path(launchers), APP=_shell_path(tmp_path))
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
