"""Without python3-tk the app says so, also when it was started from the app menu."""
from __future__ import annotations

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
