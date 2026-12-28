"""Which input the microphone recording opens on Linux when none was chosen. No sound hardware."""
from __future__ import annotations

import sys
import threading
import types
import wave
from contextlib import nullcontext

import pytest

from core import recorder as rec

RAW = "HDA Intel PCH: ALC3228 Analog (hw:0,0)"


class _Sound(types.ModuleType):
    """sounddevice with a list of devices; PortAudio's own default is the first input."""

    def __init__(self, *devices) -> None:
        super().__init__("sounddevice")
        self.devices = [{"name": name, "hostapi": 0, "max_input_channels": channels, "default_samplerate": 48000.0,
                         "index": index} for index, (name, channels) in enumerate(devices)]
        self.opened: list[int] = []

    def query_devices(self, device=None, kind=None):
        if device is None and kind is None:
            return self.devices
        if device is None:
            device = next(info["index"] for info in self.devices if info["max_input_channels"])
        return self.devices[device]

    def query_hostapis(self, _index):
        return {"name": "ALSA"}

    def RawInputStream(self, **options):
        self.opened.append(options["device"])
        return nullcontext(types.SimpleNamespace(read=lambda n: (b"\x01\x00" * n, False)))


def _opened(monkeypatch, tmp_path, sound: _Sound, platform: str = "linux", chosen: int | None = None) -> list[int]:
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    monkeypatch.setattr(sys, "platform", platform)
    recorder = rec.Recorder(mode="mic", output_path=str(tmp_path / "take.wav"), device_index=chosen)
    recorder.on_frames = lambda *_: recorder.request_stop()
    recorder.start()
    thread = recorder._thread
    assert thread is not None
    thread.join(10)
    assert not recorder.is_running() and not recorder.last_error
    return sound.opened


@pytest.mark.parametrize("others,wanted", [
    ([("pipewire", 64), ("pulse", 32), ("default", 32)], 3),
    ([("pulse", 32), ("pipewire", 64)], 2),
    ([("pulse", 32)], 1),
    ([("default", 0), ("pulse", 2)], 2),  # an output called default is no microphone
])
def test_the_sound_server_is_preferred_to_a_raw_card(monkeypatch, tmp_path, others, wanted) -> None:
    opened = _opened(monkeypatch, tmp_path, _Sound((RAW, 2), *others))
    assert opened and set(opened) == {wanted}


@pytest.mark.parametrize("platform,wanted", [("linux", 1), ("win32", 0)])
def test_the_sound_server_is_preferred_after_a_new_scan_too(monkeypatch, tmp_path, platform, wanted) -> None:
    """No input at first, as after the login: the list is made again and then looked at the same way."""
    sound = _Sound()
    found = _Sound((RAW, 2), ("default", 2)).devices

    def scan(sd) -> bool:
        sd.devices = found
        return True

    monkeypatch.setattr(rec, "_rescan_if_idle", scan)
    opened = _opened(monkeypatch, tmp_path, sound, platform)
    assert opened and set(opened) == {wanted}


def test_a_raw_card_is_used_when_there_is_nothing_else(monkeypatch, tmp_path) -> None:
    assert set(_opened(monkeypatch, tmp_path, _Sound((RAW, 2), ("HDMI (hw:0,3)", 0)))) == {0}


def test_a_chosen_microphone_stays_the_chosen_one(monkeypatch, tmp_path) -> None:
    assert set(_opened(monkeypatch, tmp_path, _Sound((RAW, 2), ("default", 2)), chosen=0)) == {0}


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_other_systems_keep_their_own_default(monkeypatch, tmp_path, platform) -> None:
    assert set(_opened(monkeypatch, tmp_path, _Sound((RAW, 2), ("default", 2)), platform)) == {0}


def test_a_malformed_entry_hides_no_microphone(monkeypatch) -> None:
    sound = _Sound((RAW, 2), ("default", 2))
    sound.devices.insert(0, {"name": None, "max_input_channels": None})
    monkeypatch.setattr(sys, "platform", "linux")
    assert rec._sound_server_input(sound) == 2


@pytest.mark.parametrize("failure", ["open", "start"])
def test_unreachable_sound_server_uses_named_system_input_at_its_own_rate(monkeypatch, tmp_path, failure):
    sound = _Sound((RAW, 1), ("pulse", 2))
    sound.devices[1]["default_samplerate"] = 44100
    attempts, frames = [], []
    block = b"\x01\x02" * 1024

    class Stream:
        closed = False

        def __init__(self, device, rate):
            self.device, self.samplerate = device, rate

        def __enter__(self):
            if self.device == 1:
                raise OSError("pulse failed to start")
            return self

        def __exit__(self, *_args):
            self.close()

        def close(self, ignore_errors=True):
            self.closed = True
            attempts.append(("close", self.device))

        def read(self, n):
            take.request_stop()
            return block, False

    def open_stream(device, samplerate, **kwargs):
        attempts.append((device, samplerate))
        if device == 1 and failure == "open":
            raise OSError("pulse disconnected")
        if device == 0 and samplerate != 48000:
            raise OSError("native rate only")
        return Stream(device, samplerate)

    # Which input opens is the subject here; a busy runner must not trim the block at Stop.
    monkeypatch.setattr(rec, "_before_stop", lambda available, _rate, _clicked: (available, False))
    monkeypatch.setattr(sound, "RawInputStream", open_stream)
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    monkeypatch.setattr(sys, "platform", "linux")
    take = rec.Recorder(str(tmp_path / "take.wav"))
    take.on_frames = lambda data, rate: frames.append((data, rate, take.fallback_mic_name))
    take.start()
    take._thread.join(10)
    assert not take.is_running() and not take.last_error
    assert frames == [(block, 48000, RAW)]
    assert take.device_index is None
    assert attempts[-3:] == [(0, 16000), (0, 48000), ("close", 0)]
    if failure == "start":
        assert attempts[-4] == ("close", 1)
    else:
        assert attempts[:2] == [(1, 16000), (1, 44100)]
    with wave.open(take.stop()) as wav:
        assert wav.getframerate() == 48000 and wav.readframes(1024) == block

    # A new take tries the server again, without keeping the old notice.
    monkeypatch.setattr(sound, "RawInputStream", _Sound.RawInputStream.__get__(sound))
    take.output_path = str(tmp_path / "again.wav")
    take.on_frames = lambda *_: take.request_stop()
    take.start()
    take._thread.join(10)
    assert not take.is_running() and not take.last_error
    assert sound.opened == [1] and take.fallback_mic_name is None


@pytest.mark.parametrize("case", ["explicit", "cancel", "stop", "read", "same", "close"])
def test_server_failure_must_not_switch_microphones(monkeypatch, tmp_path, case):
    sound = _Sound((RAW, 1), ("pulse", 2))
    if case == "same":
        sound.devices[0]["max_input_channels"] = 0
    monkeypatch.setattr(rec, "_uncertain_stream", threading.Event())
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    monkeypatch.setattr(sys, "platform", "linux")
    take = rec.Recorder(str(tmp_path / "take.wav"), device_index=1 if case == "explicit" else None)
    frames = []
    take.on_frames = lambda data, rate: frames.append(data)

    class Stream:
        closed = False

        def __enter__(self):
            if case == "close":
                raise OSError("start failed")
            return self

        def __exit__(self, *_args):
            self.closed = True

        def close(self, ignore_errors=True):
            raise OSError("unknown stream state")

        def read(self, n):
            if frames:
                raise OSError("lost server")
            return b"\x01\x00" * n, False

    def open_stream(device, **kwargs):
        sound.opened.append(device)
        if case == "cancel":
            take.startup_cancel.set()
        if case == "stop":
            take.request_stop()
        if case in ("read", "close"):
            return Stream()
        raise OSError("pulse disconnected")

    monkeypatch.setattr(sound, "RawInputStream", open_stream)
    take.start()
    take._thread.join(10)
    assert not take.is_running()
    assert sound.opened == ([1, 1] if case in ("explicit", "same") else [1])
    assert len(frames) == int(case == "read")
    assert rec._uncertain_stream.is_set() == (case == "close")
    assert take.fallback_mic_name is None


def test_bridge_installed_between_takes(monkeypatch, tmp_path):
    sound = _Sound((RAW, 2))
    assert set(_opened(monkeypatch, tmp_path, sound)) == {0}
    sound.opened.clear()
    sound._terminate = lambda: None
    sound._initialize = lambda: setattr(sound, "devices", _Sound((RAW, 2), ("pipewire", 2)).devices)
    assert set(_opened(monkeypatch, tmp_path, sound)) == {1}
    sound.opened.clear()
    assert set(_opened(monkeypatch, tmp_path, sound, chosen=0)) == {0}
