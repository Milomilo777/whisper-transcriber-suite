"""Command-line transcriptions of one user take turns, so many at once cannot exhaust memory.

Real processes run ``gui.py transcribe`` with a stub engine in a private profile.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

from tests.timing import HANG_TIMEOUT

ROOT = Path(__file__).resolve().parents[2]

STUB = """
import os, sys, time
from pathlib import Path
sys.path.insert(0, os.environ["STUB_ROOT"])
import gui
from core import transcriber

here = Path(os.environ["STUB_DIR"])
name = Path(sys.argv[1]).stem

def note(word):
    with open(here / "events", "a") as log:
        log.write(f"{word} {name} {os.getpid()}\\n")

def transcribe(task, on_progress, on_log, language_cb=None):
    note("start")
    time.sleep(0.3)  # long enough for another run to overlap, were it allowed to
    while os.environ.get("STUB_HOLD") and not (here / f"release-{name}").exists():
        time.sleep(0.05)
    note("end")

transcriber.load_model = transcriber.load_existing_model = lambda *a, **k: True
transcriber.transcribe = transcribe
note("boot")
sys.argv = ["gui.py", "transcribe", sys.argv[1]]
gui._script_main()
"""


class _Runs:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        (folder / "stub.py").write_text(STUB, encoding="utf-8")
        self.procs: dict[str, subprocess.Popen[bytes]] = {}

    def start(self, name: str, *, hold: bool = False) -> None:
        source = self.folder / f"{name}.wav"
        source.write_bytes(b"audio")
        env = dict(os.environ, STUB_ROOT=str(ROOT), STUB_DIR=str(self.folder),
                   STUB_HOLD="1" if hold else "", WTS_PROFILE_DIR=str(self.folder / "profile"),
                   PYTHONUTF8="1")
        with open(self.folder / f"{name}.out", "wb") as out:
            self.procs[name] = subprocess.Popen(
                [sys.executable, str(self.folder / "stub.py"), str(source)], cwd=self.folder,
                env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def events(self) -> list[list[str]]:
        log = self.folder / "events"
        return [line.split() for line in log.read_text().splitlines()] if log.exists() else []

    def output(self, name: str) -> str:
        return (self.folder / f"{name}.out").read_text(encoding="utf-8", errors="replace")

    def wait_for(self, what: Callable[[], Any]) -> None:
        deadline = time.monotonic() + HANG_TIMEOUT
        while not what():
            assert time.monotonic() < deadline, (
                self.events(), {name: self.output(name) for name in self.procs})
            time.sleep(0.05)

    def started(self, name: str) -> bool:
        return any(e[:2] == ["start", name] for e in self.events())

    def waiting(self, name: str) -> bool:
        return "waiting for another transcription" in self.output(name)

    def kill(self, name: str) -> None:
        """Kill the Python process itself (a venv's python.exe may only be its launcher)."""
        pid = next(int(e[2]) for e in self.events() if e[1] == name)
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        self.procs[name].wait(HANG_TIMEOUT)

    def release(self, name: str) -> int:
        (self.folder / f"release-{name}").touch()
        return self.procs[name].wait(HANG_TIMEOUT)


@pytest.fixture
def runs(tmp_path: Path) -> Iterator[_Runs]:
    made = _Runs(tmp_path)
    try:
        yield made
    finally:
        for name, proc in made.procs.items():
            (tmp_path / f"release-{name}").touch()
        for proc in made.procs.values():
            try:
                proc.wait(HANG_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_five_runs_started_together_go_one_after_another(runs: _Runs) -> None:
    names = [f"file{n}" for n in range(5)]
    for name in names:
        runs.start(name)
    codes = [runs.procs[name].wait(HANG_TIMEOUT) for name in names]
    assert codes == [0] * 5, [runs.output(name) for name in names]
    order = [e for e in runs.events() if e[0] != "boot"]
    assert [e[0] for e in order] == ["start", "end"] * 5, order
    assert [e[1] for e in order[::2]] == [e[1] for e in order[1::2]]
    assert sorted(e[1] for e in order[::2]) == names


def test_a_killed_run_frees_the_turn_and_a_waiting_run_can_be_stopped(runs: _Runs) -> None:
    runs.start("holder", hold=True)
    runs.wait_for(lambda: runs.started("holder"))
    assert not runs.waiting("holder"), "a single run must not wait"
    runs.start("stopped", hold=True)
    runs.wait_for(lambda: runs.waiting("stopped"))
    runs.start("next", hold=True)
    runs.wait_for(lambda: runs.waiting("next"))

    runs.kill("stopped")
    assert not runs.started("next"), "stopping a waiting run must not free the holder's turn"
    runs.kill("holder")
    runs.wait_for(lambda: runs.started("next"))
    assert runs.release("next") == 0, runs.output("next")
    assert not runs.started("stopped")
