"""PYTHONHOME / PYTHONPATH of another program must not stop the installed or portable app."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import _proc, diarization, hardware_probe, optional_deps, process_exit, separator
from tests.timing import HANG_TIMEOUT

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def installed(monkeypatch):
    """The state of an app that was started with ``python -E``."""
    monkeypatch.setattr(_proc.sys, "flags", SimpleNamespace(ignore_environment=1))


def test_every_launcher_of_the_embedded_python_ignores_foreign_variables():
    lines = [line for name in ("installer_embed.iss", "build_embed_installer.bat")
             for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
             if "gui.py" in line and "pythonw.exe" in line
             and not line.lstrip().startswith((";", "REM"))]
    assert len(lines) == 5
    for line in lines:
        assert re.search(r'-B -E "+[^"]*gui\.py', line), line


def test_installed_launchers_and_workers_prevent_untracked_bytecode(tmp_path):
    script = (ROOT / "installer_embed.iss").read_text(encoding="utf-8")
    lines = [line for line in script.splitlines() if "gui.py" in line and "pythonw.exe" in line
             and not line.startswith(";")]
    assert len(lines) == 4
    assert all('-B -E ""{app}\\gui.py""' in line for line in lines)
    assert "CompareText(Arguments, '-B -E " in script
    (tmp_path / "sample.py").write_text("value = 1", encoding="utf-8")
    code = ("from core import _proc; import subprocess, sys; "
            "subprocess.run([*_proc.python_command(), '-c', 'import sample'], "
            "cwd=sys.argv[1], check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))")
    subprocess.run([sys.executable, "-B", "-E", "-c", code, str(tmp_path)], cwd=ROOT,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True, timeout=HANG_TIMEOUT)
    assert not list(tmp_path.rglob("*.pyc"))


def test_an_upgrade_still_recognises_the_old_and_the_new_shortcuts():
    for name in ("installer_embed.iss", "installer.iss"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for start in ("'\"'", "'-E \"'", "'-B -E \"'"):
            assert f"CompareText(Arguments, {start} + ExpandConstant('{{app}}\\gui.py')" in text


def test_child_processes_of_the_installed_app_keep_the_switch(installed, monkeypatch, tmp_path):
    python = [sys.executable, "-E"]
    assert _proc.python_command() == python
    assert diarization._worker_command() == [*python, "-u", "-m", "core.diarization_worker"]
    assert hardware_probe._command("cuda", tmp_path / "r")[:4] == [*python, "-u", "-c"]
    script = tmp_path / "gui.py"
    script.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", [str(script)])
    assert process_exit.relaunch_command() == [*python, str(script)]
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **_kw: seen.append(cmd))
    separator._run_demucs_cli("a.wav", tmp_path, model="m", log=None)
    assert seen[0][:4] == [*python, "-m", "demucs"]


def test_a_source_run_keeps_the_developers_variables(monkeypatch):
    monkeypatch.setattr(_proc.sys, "flags", SimpleNamespace(ignore_environment=0))
    assert _proc.python_command() == [sys.executable]


def test_the_service_workers_use_the_shared_command():
    for name in ("live_service", "transcription_service", "voice_clone_service"):
        text = (ROOT / "app/services" / f"{name}.py").read_text(encoding="utf-8")
        assert '[*python_command(), "-u", "-m", ' in text
        assert "[sys.executable, \"-u\"" not in text


def test_pip_gets_no_foreign_python_folders(installed, monkeypatch):
    monkeypatch.setenv("PYTHONHOME", "C:/OldPython27")
    monkeypatch.setenv("PYTHONPATH", "C:/other")
    monkeypatch.setattr(optional_deps.storage, "temp_dir", lambda: None)
    env = optional_deps._pip_environment()
    assert env is not None
    assert not {"PYTHONHOME", "PYTHONPATH"} & set(env)


def test_a_worker_started_with_the_switch_survives_foreign_folders(tmp_path):
    (tmp_path / "logging.py").write_text("raise SystemExit('foreign logging')", encoding="utf-8")
    env = dict(os.environ, PYTHONHOME=str(tmp_path / "nothing"), PYTHONPATH=str(tmp_path), PYTHONSAFEPATH="1")
    code = ("import sys; from core import _proc; import logging; "
            "print(_proc.python_command()[1:], sys.flags.ignore_environment)")
    run = subprocess.run([sys.executable, "-E", "-c", code], env=env, cwd=ROOT,
                         capture_output=True, text=True, timeout=HANG_TIMEOUT)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "['-E'] 1"


@pytest.mark.parametrize(("switch", "frozen", "left"), [("-E", False, False), ("-B", False, True), ("-E", True, True)])
def test_a_foreign_tcl_library_is_dropped_only_where_the_app_brings_its_own(tmp_path, switch, frozen, left):
    code = ("import os, sys, gui; from core import process_exit; "
            f"sys.frozen = {frozen}; "
            "process_exit.consume_wait_for_pid = lambda argv: (print('TCL_LIBRARY' in os.environ), sys.exit(0)); "
            "gui.main()")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(TCL_LIBRARY=str(tmp_path / "gone"), TK_LIBRARY=str(tmp_path / "gone"))
    run = subprocess.run([sys.executable, switch, "-c", code], env=env, cwd=ROOT,
                         capture_output=True, text=True, timeout=HANG_TIMEOUT)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == str(left)
