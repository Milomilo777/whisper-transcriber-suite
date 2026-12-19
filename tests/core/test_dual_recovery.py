"""A single lease protects both original tracks and the shared Live journal."""
import os
import random
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

from core import live, recording_recovery as recovery


def dual_take(root):
    folder = root / "live" / "meeting"
    folder.mkdir(parents=True)
    mic = folder / recovery.LIVE_AUDIO
    lease = recovery.CaptureLease(mic, dual=True)
    computer = folder / recovery.COMPUTER_AUDIO
    assert os.path.samestat(lease.computer_stamp, computer.stat())
    live.write_wav(str(mic), b"\x01\x00" * 16000, 16000)
    live.write_wav(str(computer), b"\x02\x00" * 24000, 48000)
    return lease, mic, computer


def test_dual_cleanup_retires_both_tracks_and_never_touches_peer(tmp_path):
    lease, mic, computer = dual_take(tmp_path)
    try:
        assert recovery.find_recordings(tmp_path) == []
    finally:
        lease.finish()
    assert recovery.find_recordings(tmp_path) == []
    assert mic.exists() and computer.exists()
    other = mic.parent.parent / "collision"
    other.mkdir()
    original = other / recovery.COMPUTER_AUDIO
    original.write_bytes(b"another take")
    with pytest.raises(FileExistsError):
        recovery.CaptureLease(other / recovery.LIVE_AUDIO, dual=True)
    assert original.read_bytes() == b"another take"
    assert set(other.iterdir()) == {original}


@pytest.mark.parametrize("name", [
    "live-session.wav.bak", "\u0648\u0627\u0648.wav", "\u0e40\u0e2a\u0e35\u0e22\u0e07.wav",
    "\u1ea3nh.wav",
])
def test_dual_marker_requires_canonical_microphone_name(tmp_path, name):
    with pytest.raises(ValueError):
        recovery.CaptureLease(tmp_path / name, dual=True)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("side", ["mic", "loopback"])
def test_replaced_dual_track_cannot_block_or_impersonate_peer(tmp_path, side):
    lease, mic, computer = dual_take(tmp_path)
    lease.release()
    saved = {item.source: item for item in recovery.find_recordings(tmp_path)}
    foreign = tmp_path / "other.wav"
    live.write_wav(str(foreign), b"\x03\x00" * 16000, 16000)
    lost, kept = (mic, computer) if side == "mic" else (computer, mic)
    foreign.replace(lost)
    with pytest.raises(OSError):
        saved[side].save_copy(tmp_path)
    if lost.stat().st_ino:
        peer, = recovery.find_recordings(tmp_path)
        assert peer.source != side
        assert peer.save_copy(tmp_path).read_bytes() == kept.read_bytes()


def test_damaged_track_preserves_peer_and_text(tmp_path):
    lease, mic, computer = dual_take(tmp_path)
    lease.release()
    mic.write_bytes(b"RIFF")
    mic.with_name("live-journal-other.txt").write_bytes(b"Computer: hello\n")
    entries = {item.source: item for item in recovery.find_recordings(tmp_path)}
    assert entries["mic"].seconds is None and entries["mic"].has_text
    assert entries["loopback"].seconds == 0.5 and entries["loopback"].has_text
    with pytest.raises(OSError):
        entries["mic"].save_copy(tmp_path)
    with recovery._claim(mic.parent):
        with pytest.raises(OSError):
            entries["loopback"].save_copy(tmp_path)
    assert entries["loopback"].save_copy(tmp_path).read_bytes() == computer.read_bytes()


def test_dual_marker_cannot_bypass_known_file_id_with_zero(tmp_path):
    lease, mic, computer = dual_take(tmp_path)
    lease.release()
    lease.path.write_bytes(f"dual\n{mic.stat().st_ino}\n0".encode())
    entries = recovery.find_recordings(tmp_path)
    assert entries[0].source == "mic"
    assert len(entries) == (1 if computer.stat().st_ino else 2)


@pytest.mark.parametrize("bad", [b"dual\n5\n", b"dual\n7\n4\n2", b"dual\n../audio.wav\n6"])
def test_malformed_marker_cannot_authorize_recovery(tmp_path, bad):
    lease, mic, _ = dual_take(tmp_path)
    lease.release()
    mic.with_name(recovery.JOURNAL).write_bytes(b"Me: hello\n")
    lease.path.write_bytes(bad)
    assert recovery.find_recordings(tmp_path) == []


_CAPTURE = r"""
import sys
import time
from pathlib import Path
from core import recording_recovery as recovery
from core.recorder import _CaptureWave

folder = Path(sys.argv[1])
mic = folder / recovery.LIVE_AUDIO
lease = recovery.CaptureLease(mic, dual=True)
a = _CaptureWave(str(mic), 16000, lease.audio_stamp)
b = _CaptureWave(str(folder / recovery.COMPUTER_AUDIO), 48000, lease.computer_stamp)
journal = (folder / recovery.JOURNAL).open("xb", buffering=0)
for i in range(int(sys.argv[2])):
    if i % 3 == 0:
        a.writeframes(b"\x01\x00" * 160)
    elif i % 3 == 1:
        b.writeframes(b"\x02\x00" * 480)
    else:
        journal.write("Me: \u0645\u06cc\u200c\u0631\u0648\u0645\n".encode())
(folder / "ready").touch()
time.sleep(60)
"""


@pytest.mark.parametrize("step", [2, *random.Random(71).sample(range(3, 180), 3)])
def test_kill_mid_capture_recovers_every_published_block(tmp_path, step):
    folder = tmp_path / "live" / "meeting \u4f1a\u8bae"
    folder.mkdir(parents=True)
    with subprocess.Popen(
        [sys.executable, "-c", _CAPTURE, str(folder), str(step)],
        cwd=Path(__file__).resolve().parents[2],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        try:
            deadline = time.monotonic() + 15
            while not (folder / "ready").exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            assert recovery.find_recordings(tmp_path) == []
        finally:
            proc.kill()
    # Windows can signal process death slightly before retiring its byte
    # locks. Wait for the OS lock itself, not for a successful discovery.
    deadline = time.monotonic() + 5
    while True:
        try:
            with recovery._claim(folder):
                break
        except BlockingIOError:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    entries = {item.source: item for item in recovery.find_recordings(tmp_path)}
    assert set(entries) == {"mic", "loopback"}
    assert (folder / recovery.JOURNAL).read_text(encoding="utf-8") == (
        "Me: \u0645\u06cc\u200c\u0631\u0648\u0645\n" * (step // 3)
    )
    for side, rate, count, value in (
        ("mic", 16000, (step + 2) // 3, 1),
        ("loopback", 48000, (step + 1) // 3, 2),
    ):
        entry = entries[side]
        assert entry.has_text == (step >= 3)
        path = entry.save_copy(tmp_path)
        assert side in path.name
        with wave.open(str(path), "rb") as stream:
            assert stream.getframerate() == rate
            assert stream.readframes(100000) == bytes([value, 0]) * (count * rate // 100)
