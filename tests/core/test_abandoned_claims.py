"""A crash during an export must not block its file names, and a live or foreign reservation must hold."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from core import convert
from core import transcriber as tr

SEGMENTS = [{"start": 0.0, "end": 1.0, "text": "hello"}]

ROOT = Path(__file__).resolve().parents[2]
CHILD = """
import os, sys
from core import convert, transcriber as tr
def stop(*_args, **_kwargs):
    if sys.argv[2] == "crash":
        os._exit(9)
    print("held", flush=True)
    sys.stdin.read()
    os._exit(9)
convert._install_new_output = stop
tr._write_outputs(sys.argv[1], [{"start": 0.0, "end": 1.0, "text": "a"}], sys.argv[1] + ".mp4", ["srt", "json"],
                  template="{base}.{ext}")
"""


def _child(base: Path, how: str) -> subprocess.Popen[str]:
    return subprocess.Popen([sys.executable, "-c", CHILD, str(base), how], cwd=ROOT, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def _export(base: Path) -> list[str]:
    return [os.path.basename(p) for p in tr._write_outputs(
        str(base), SEGMENTS, f"{base}.mp4", ["srt", "json"], template="{base}.{ext}")]


def _hidden(folder: Path, pattern: str = ".*") -> list[str]:
    return sorted(p.name for p in folder.glob(pattern))


def _record(folder: Path, name: str = "talk.srt") -> Path:
    return Path(tr._output_claim_path(str(folder / name)))


@pytest.fixture(scope="module")
def crash_site(tmp_path_factory):
    folder = tmp_path_factory.mktemp("crash")
    child = _child(folder / "talk", "crash")
    child.communicate(timeout=240)
    assert child.returncode == 9
    assert _hidden(folder, ".wts-*.claim") and len(_hidden(folder, ".convert-*.part")) == 1
    return folder


@pytest.fixture
def crashed(crash_site, tmp_path):
    return Path(shutil.copytree(crash_site, tmp_path / "folder"))


def test_the_next_export_takes_the_name_of_a_crashed_one(crashed):
    assert _export(crashed / "talk") == ["talk.srt", "talk.json"]
    assert _hidden(crashed) == []


def test_a_running_export_keeps_its_names(tmp_path):
    child = _child(tmp_path / "talk", "hold")
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "held"
        assert _export(tmp_path / "talk") == ["talk (1).srt", "talk (1).json"]
        assert len(_hidden(tmp_path, ".convert-*.part")) == 1
        # The number alone may lie (another container): the open file still protects it.
        marker = _record(tmp_path)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(convert, "_process_started", lambda _pid: (_ for _ in ()).throw(LookupError()))
            assert not convert.reclaim_output_name(str(marker))
        assert marker.exists()
    finally:
        child.communicate("", timeout=240)
    assert _export(tmp_path / "talk") == ["talk.srt", "talk.json"]
    assert _hidden(tmp_path) == []


@pytest.mark.parametrize("change", [
    {"machine": "0" * 32}, {"machine": ""}, {"pid": 0}, {"pid": "x"}, {"started": 0.0}, {"part": "../../talk"}, None,
])
def test_a_reservation_that_is_not_certainly_ours_and_dead_stays(crashed, change):
    marker = _record(crashed)
    record = json.loads(marker.read_text("ascii"))
    marker.write_text("" if change is None else json.dumps({**record, **change}), "ascii")
    before = marker.read_bytes(), _hidden(crashed)
    assert _export(crashed / "talk") == ["talk (1).srt", "talk (1).json"]
    assert (marker.read_bytes(), _hidden(crashed)) == before


def test_a_computer_without_an_identity_reclaims_nothing(crashed, monkeypatch):
    monkeypatch.setattr(convert, "_machine_key", lambda: "")
    assert _export(crashed / "talk") == ["talk (1).srt", "talk (1).json"]


def test_the_process_number_decides_only_with_its_start_time(crashed, monkeypatch):
    marker = _record(crashed)
    started = json.loads(marker.read_text("ascii"))["started"]
    for now in (started, 0.0):  # still running, or it cannot be told
        monkeypatch.setattr(convert, "_process_started", lambda _pid, now=now: now)
        assert not convert.reclaim_output_name(str(marker))
    monkeypatch.setattr(convert, "_process_started", lambda _pid: started + 60)  # the number was given out again
    assert convert.reclaim_output_name(str(marker))
    assert not marker.exists()


def test_the_record_names_no_person_and_no_computer(crashed):
    text = _record(crashed).read_text("ascii").lower()
    names = [os.environ.get(key, "").lower() for key in ("COMPUTERNAME", "USERNAME", "USER", "HOSTNAME")]
    assert set(json.loads(text)) == {"machine", "pid", "started", "part"}
    assert not [name for name in names if len(name) > 3 and name in text]


def test_a_promised_private_name_is_used_once(tmp_path):
    marker = tr._output_claim_path(str(tmp_path / "talk.srt"))
    claim = convert.OutputClaim(marker, os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    claim.record_owner()
    first, second = (convert._staging_token(str(tmp_path / "talk.srt")) for _ in range(2))
    assert first == claim.part != second
    claim.release()
    assert _hidden(tmp_path) == [] and not convert._promised_parts
