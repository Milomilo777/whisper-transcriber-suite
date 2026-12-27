"""Without python3-tk the app says so, also when it was started from the app menu."""
from __future__ import annotations

import importlib.abc
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

import gui


@pytest.mark.parametrize("tools, expected", [
    ({"zenity", "notify-send"}, ["zenity"]),
    ({"notify-send"}, ["notify-send"]),
    (set(), []),
])
def test_missing_tkinter_is_shown(monkeypatch, capsys, tools, expected):
    ran: list[list[str]] = []

    def run(command, **_kwargs):
        ran.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setitem(sys.modules, "tkinter", None)
    monkeypatch.setattr(shutil, "which", lambda name: name if name in tools else None)
    monkeypatch.setattr(subprocess, "run", run)
    assert not gui._tkinter_ready()
    assert "sudo apt install python3-tk" in capsys.readouterr().err
    assert [c[0] for c in ran] == expected
    assert all("sudo apt install python3-tk" in c[-1] for c in ran)


def test_a_failing_dialog_falls_through(monkeypatch):
    ran: list[str] = []

    def run(command, **_kwargs):
        ran.append(command[0])
        return subprocess.CompletedProcess(command, 255 if command[0] == "zenity" else 0)

    monkeypatch.setitem(sys.modules, "tkinter", None)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    assert not gui._tkinter_ready()
    assert ran == ["zenity", "kdialog"]


def test_present_tkinter_needs_no_message(monkeypatch):
    pytest.importorskip("tkinter")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("no dialog"))
    assert gui._tkinter_ready()


def test_the_appimage_names_its_missing_system_library_and_the_readme_command(monkeypatch, capsys):
    # tkinter is in the image: python3-tk cannot help there.
    class Missing(importlib.abc.MetaPathFinder):
        def find_spec(self, name, _path, _target=None):
            if name == "tkinter":
                raise ImportError("libfontconfig.so.1: cannot open shared object file: No such file or directory")

    monkeypatch.delitem(sys.modules, "tkinter", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Missing(), *sys.meta_path])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert not gui._tkinter_ready()
    text = capsys.readouterr().err
    assert "libfontconfig.so.1" in text
    assert "python3-tk" not in text and "Install tkinter" not in text
    readme = (Path(__file__).parents[1] / "platform/linux/README.md").read_text(encoding="utf-8")
    commands = re.findall(r"^(sudo (?:apt|dnf) install .*(?:alsa-lib|libasound2).*?) +# ", readme, re.M)
    assert len(commands) == 3
    assert all(command in text for command in commands)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux display")
def test_linux_missing_display(monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    assert not gui._tkinter_ready()
    assert "DISPLAY" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "linux", reason="Linux display")
def test_display_advice_is_translatable(monkeypatch, capsys):
    from app import i18n

    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(i18n, "_", lambda text: "translated " + text)
    assert not gui._tkinter_ready()
    assert "translated " in capsys.readouterr().err
