"""Exercise the actual player child and ffmpeg. Never open a hardware device."""
from __future__ import annotations

from array import array
import math
import shutil
import sys
import threading
import time
from types import SimpleNamespace
import wave

import pytest

from core.sound_player import SoundPlayer, _Output, _Playback


@pytest.fixture()
def recording(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for sound playback")
    path = tmp_path / "گفت‌وگو 中文.wav"
    samples = array("h", [0]) * (48000 * 4)
    for second in (1, 2, 3):
        start = second * 48000
        for i in range(4800):
            samples[start + i] = int(18000 * math.sin(2 * math.pi * i / 48))
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", ""))
        stream.writeframes(samples.tobytes())
    return str(path)


def wait_for(predicate):
    deadline = time.monotonic() + 10
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.mark.parametrize("rate", [1.0, 1.5])
def test_actual_pcm_and_clock(recording, tmp_path, rate):
    path = tmp_path / "heard.raw"
    player = SoundPlayer(pcm_path=str(path))
    try:
        start = time.monotonic()
        player.open(recording, 0, 500)
        player.set_rate(rate)
        player.play()
        wait_for(lambda: path.exists() and path.stat().st_size)
        cold = time.monotonic() - start
        wait_for(lambda: player.get_time() > 1100)
        cursor = player.get_time()
        actual = 500 + rate * path.stat().st_size / 192
        assert abs(cursor - actual) < 80
        wait_for(lambda: player.state in ("Ended", "Error"))
        assert player.state == "Ended", player.error
        pcm = array("h", path.read_bytes())[::2]
        errors = []
        for second in (1, 2, 3):
            begin = round((second - 0.75) * 48000 / rate)
            onset = next(i for i in range(begin, len(pcm)) if abs(pcm[i]) > 1000)
            errors.append(round(500 + onset / 48 * rate - second * 1000, 2))
        assert max(map(abs, errors)) < 80
        previous_size = path.stat().st_size
        start = time.monotonic()
        player.seek(2500)
        player.play()
        wait_for(lambda: path.stat().st_size > previous_size)
        warm = time.monotonic() - start
        print(f"{rate=} {cold=:.3f} {warm=:.3f} {errors=} clock={cursor-actual:.1f}ms")
    finally:
        player.close()
    wait_for(player.closed.is_set)


def test_seek_burst_pause_stop_and_bad_track(recording, tmp_path):
    player = SoundPlayer(pcm_path=str(tmp_path / "capture.raw"))
    try:
        player.open(recording, None)
        player.play()
        wait_for(lambda: player.get_time() > 100)
        for i in range(50):
            player.seek(40 * i)
        wait_for(lambda: player.get_time() > 2100)
        player.pause()
        time.sleep(0.2)
        position = player.get_time()
        time.sleep(0.15)
        assert 2100 <= position == player.get_time() < 2700
        player.play()
        wait_for(lambda: player.get_time() > position + 100)
        player.stop()
        assert player.get_time() == 0
        player.open(recording, 1)
        player.play()
        wait_for(lambda: player.state == "Error")
        assert player.error
    finally:
        player.close()
    wait_for(player.closed.is_set)


def test_paused_device_is_quiet_then_closed():
    calls = []
    output = _Output()
    stream = SimpleNamespace(active=True, abort=lambda: calls.append("abort"),
                             start=lambda: calls.append("start"), close=lambda: calls.append("close"))
    output.stream = stream
    output.interrupt(close=False)
    assert calls == ["abort"]
    assert output.stream is stream
    output.interrupt(close=True)
    assert calls[-1] == "close"
    assert output.stream is None


@pytest.mark.parametrize("lost", [0, 1, 2])
def test_output_retries_only_once(recording, monkeypatch, lost):
    calls = []
    sent = []
    worker = _Playback()

    def write(block):
        if calls.count("open") <= lost:
            raise RuntimeError("device unplugged")
        sent.append(block)
        worker.pending.set()

    def output(**kwargs):
        assert kwargs["channels"] == 2
        calls.append("open")
        return SimpleNamespace(start=lambda: None, abort=lambda: None, close=lambda: None,
                               write=write, active=True, latency=0)

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
        RawOutputStream=output, query_devices=lambda: [],
        _terminate=lambda: calls.append("terminate"), _initialize=lambda: calls.append("init")))
    worker.version = 1
    worker.position = 0
    if lost < 2:
        worker._play(0, recording, 0, 1, None)
        assert sent and calls.count("open") == lost + 1
    else:
        with pytest.raises(RuntimeError, match="unplugged"):
            worker._play(0, recording, 0, 1, None)
        assert not sent and calls.count("open") == 2
    assert calls.count("init") == int(lost != 0)


def test_late_report_cannot_move_a_new_recording():
    import io
    player = SoundPlayer()
    player.seek(4000)
    player.seek(200)
    player._disconnected = threading.Event()
    player._reports(io.BytesIO(b'[1,"Playing",4500,""]\n'))
    assert player.get_time() == 200 and not player.is_playing()
    player.close()
    assert player.closed.is_set()


def test_new_disconnect_after_success_has_its_own_retry(recording, monkeypatch):
    worker = _Playback()
    worker.version = 1
    retries = []

    def write(block, path, retry):
        retries.append(retry)
        if len(retries) in (2, 4):
            raise OSError("unplugged")
        if len(retries) == 5:
            worker.pending.set()
        return 0.0

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace())
    monkeypatch.setattr(worker.output, "write", write)
    worker._play(0, recording, 0, 1, None)
    assert retries == [False, False, True, False, True]
