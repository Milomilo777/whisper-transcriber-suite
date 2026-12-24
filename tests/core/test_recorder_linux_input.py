"""Which input the microphone recording opens on Linux when none was chosen. No sound hardware."""
from __future__ import annotations

import sys
import types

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
        raise RuntimeError("no stream in this test")


def _opened(monkeypatch, tmp_path, sound: _Sound, platform: str = "linux", chosen: int | None = None) -> list[int]:
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    monkeypatch.setattr(sys, "platform", platform)
    recorder = rec.Recorder(mode="mic", output_path=str(tmp_path / "take.wav"), device_index=chosen)
    recorder.start()
    thread = recorder._thread
    assert thread is not None
    thread.join(10)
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
