"""tools/connection_check.py catches a known connection and never passes a check that did not work."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tools import connection_check as cc

ROOT = Path(__file__).resolve().parent.parent
windows = pytest.mark.skipif(sys.platform != "win32", reason="reads the Windows connection table")

# Stands in for the app: a profile, a watched folder, a transcript, and one connection or UDP socket of its own.
APP = '''
import json, os, socket, sys, time
from pathlib import Path
settings = json.loads((Path(os.environ["WTS_PROFILE_DIR"]) / "config" / "config.json").read_text(encoding="utf-8"))
assert settings["model"]["name"] == "faster-whisper-tiny"
assert settings["telemetry_opt_in"] is False and settings["update_check_enabled"] is False
if MODE == "ends": sys.exit()
watched = Path(settings["watched_folder"])
while not (watched / "speech.mp3").exists(): time.sleep(0.05)
if MODE == "connects":
    s = socket.socket(); s.settimeout(1)
    try: s.connect((ADDRESS, PORT))
    except OSError: pass
if MODE == "sends":
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for _ in range(10): u.sendto(b"x", (ADDRESS, PORT)); time.sleep(0.05)
if MODE != "silent": (watched / "speech.txt").write_text("Hello.", encoding="utf-8")
time.sleep(60)
'''


@pytest.mark.parametrize("address, outside", [
    ("127.0.0.1", False), ("127.9.9.9", False), ("::1", False), ("0.0.0.0", False), ("::", False),
    ("::ffff:127.0.0.1", False), ("192.168.1.7", True), ("203.0.113.1", True), ("::ffff:203.0.113.1", True),
    ("fe80::1%12", True), ("2001:db8::1", True),
])
def test_what_counts_as_another_computer(address, outside):
    assert cc.is_outside(address) is outside


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    if not cc._network_address():
        pytest.skip("no network address")
    looked: list[int] = []

    def names() -> dict[str, set[str]]:
        looked.append(1)
        old = {"known.example": {cc._network_address()}}
        return old if len(looked) == 1 else {**old, "new.example": {"203.0.113.9"}}

    monkeypatch.setattr(cc, "_dns_names", names)
    monkeypatch.setattr(cc, "self_test", list)
    (tmp_path / "speech.mp3").write_bytes(b"x")

    def _run(mode: str, *options: str) -> tuple[int, str]:
        with cc.socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
        (tmp_path / "gui.py").write_text(
            f"MODE, ADDRESS, PORT = {mode!r}, {cc._network_address()!r}, {port}\n{APP}", encoding="utf-8")
        code = cc.main([str(tmp_path), "--media", str(tmp_path / "speech.mp3"), "--start", "0.5", "--idle", "0.5",
                        "--transcription", "15" if mode != "silent" else "1", *options])
        told = capsys.readouterr()
        return code, told.out + told.err

    return _run


@windows
def test_the_self_test_catches_a_known_connection_and_a_blind_recorder(monkeypatch):
    if not cc._network_address():
        pytest.skip("no network address")
    assert cc.main(["--self-test"]) == 0
    monkeypatch.setattr(cc.Recorder, "_keep", lambda *_a: None)
    assert cc.main(["--self-test"]) == 2


@windows
@pytest.mark.parametrize("mode, options, code, said", [
    ("connects", ["--work-offline"], 1, "Connections to another computer: 1\n"),
    ("connects", [], 0, "[known.example]  transcription"),
    ("connects", [], 0, "whole computer: new.example\n"),
    ("sends", ["--work-offline"], 1, "where they send to is unknown): 1\n"),
    ("sends", [], 0, "where they send to is unknown): 1\n"),
    ("quiet", ["--work-offline"], 0, "Connections to another computer: 0\n"),
    ("ends", ["--work-offline"], 2, "the app ended by itself"),
    ("silent", ["--work-offline"], 2, "no transcript was made"),
])
def test_a_run_reports_what_the_build_did(run, mode, options, code, said):
    got, text = run(mode, *options)
    assert got == code and said in text, text


@windows
def test_a_missing_model_is_said_before_the_start(run):
    with pytest.raises(SystemExit) as stopped:
        run("quiet", "--hub-folder", "nowhere")
    assert stopped.value.code == 2


@windows
def test_a_recorder_that_dies_is_not_a_clean_result(run, monkeypatch):
    def broken(_kind):
        raise PermissionError("no table")

    monkeypatch.setattr(cc.psutil, "net_connections", broken)
    code, text = run("quiet", "--work-offline")
    assert code == 2 and "the recorder stopped" in text


@windows
def test_the_build_does_not_outlive_a_stopped_check(tmp_path):
    script = ("import sys, time; from tools.connection_check import ProcessTree; "
              "print(ProcessTree([sys.executable, '-c', 'import time; time.sleep(60)']).process.pid, flush=True); "
              "time.sleep(60)")
    check = subprocess.Popen([sys.executable, "-c", script], cwd=ROOT, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, text=True, creationflags=0x08000000)
    assert check.stdout is not None
    build = cc.psutil.Process(int(check.stdout.readline()))
    # A venv's python.exe starts the real one, which holds the job; the build is a child of that.
    for process in {build.parent().pid: build.parent(), check.pid: check}.values():
        process.kill()
    check.wait(20)
    check.stdout.close()
    build.wait(20)
