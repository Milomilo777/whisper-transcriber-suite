"""Tests for the audio recorder module."""
from __future__ import annotations

import os
import sys
import types
import wave
from pathlib import Path

import pytest

from core import recorder as rec

from tests.timing import HANG_TIMEOUT


# ---------- availability -------------------------------------------------------


def test_mic_available_false_when_module_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    assert rec.mic_available() is False
    assert "sounddevice" in rec.mic_availability_reason()


def test_loopback_available_false_on_non_windows(monkeypatch):
    monkeypatch.setattr(os, "name", "posix")
    assert rec.loopback_available() is False
    assert "Windows" in rec.loopback_availability_reason()


def test_loopback_available_false_when_pyaudio_missing(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    assert rec.loopback_available() is False


def test_mic_available_false_when_portaudio_fails_to_load(monkeypatch):
    """sounddevice can raise a non-ImportError at import time — its
    documented "PortAudio library not found" OSError (a missing/broken
    native lib, common on Linux without libportaudio2). That must degrade to
    False instead of escaping into a UI callback.
    """
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert rec.mic_available() is False
    reason = rec.mic_availability_reason()
    assert "sounddevice" in reason
    assert "PortAudio" in reason


@pytest.mark.parametrize("platform, tools, error, command", [
    ("linux", {"apt"}, "PortAudio library not found", "sudo apt install libportaudio2"),
    ("linux", {"dnf"}, "PortAudio library not found", "sudo dnf install portaudio"),
    ("linux", {"pacman"}, "PortAudio library not found", "sudo pacman -S portaudio"),
    ("linux", set(), "PortAudio library not found", "libportaudio2 / portaudio"),
    ("linux", {"apt"}, "libasound.so.2: cannot open shared object file", ""),
    ("linux", {"apt"}, "Error initializing PortAudio: PulseAudio_Initialize: Can't connect to server", ""),
    ("linux", {"apt"}, None, ""),
    ("win32", {"apt"}, "PortAudio library not found", ""),
])
def test_the_missing_library_of_linux_is_named(monkeypatch, platform, tools, error, command):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(rec, "_import_failure", lambda _name: OSError(error) if error else None)
    monkeypatch.setattr(rec.shutil, "which", lambda name: f"/usr/bin/{name}" if name in tools else None)
    assert rec.portaudio_install_command() == command


@pytest.mark.parametrize("platform, tools, running, plugin, command", [
    ("linux", {"apt"}, {"pipewire", "pipewire-pulse"}, None, "sudo apt install pipewire-alsa"),
    ("linux", {"dnf"}, {"pipewire"}, None, "sudo dnf install pipewire-alsa"),
    ("linux", {"pacman"}, {"pipewire"}, None, "sudo pacman -S pipewire-alsa"),
    # Ubuntu 22.04 runs PipeWire too, for the screen only.
    ("linux", {"apt"}, {"pipewire", "pulseaudio"}, None, "sudo apt install libasound2-plugins"),
    ("linux", {"dnf"}, {"pulseaudio"}, None, "sudo dnf install alsa-plugins-pulseaudio"),
    ("linux", {"pacman"}, {"pulseaudio"}, None, "sudo pacman -S pulseaudio-alsa"),
    # The bridge is there, no sound server runs, or nobody knows how to install it: another cause.
    ("linux", {"apt"}, {"pipewire"}, "pipewire", ""),
    ("linux", {"apt"}, {"pipewire", "pulseaudio"}, "pulse", ""),
    ("linux", {"apt"}, {"bash"}, None, ""),
    ("linux", set(), {"pipewire"}, None, ""),
    ("darwin", {"apt"}, {"pipewire"}, None, ""),
])
def test_the_missing_bridge_to_the_sound_server_is_named(monkeypatch, tmp_path, platform, tools, running, plugin,
                                                         command):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(rec, "_ALSA_PLUGIN_DIRS", (str(tmp_path / "none"), str(tmp_path)))
    monkeypatch.setattr(rec, "_running_programs", lambda: running)
    monkeypatch.setattr(rec.shutil, "which", lambda name: f"/usr/bin/{name}" if name in tools else None)
    if plugin:
        (tmp_path / f"libasound_module_pcm_{plugin}.so").touch()
    assert rec._sound_bridge_command() == command


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_running_programs_are_found_by_name():
    assert Path("/proc/self/comm").read_text(encoding="utf-8").strip() in rec._running_programs()


def test_loopback_available_false_when_pyaudio_fails_to_load(monkeypatch):
    """Same native-load guard for pyaudiowpatch (e.g. a DLL-load OSError)."""
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyaudiowpatch":
            raise OSError("DLL load failed while importing _portaudio")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert rec.loopback_available() is False
    assert "could not be loaded" in rec.loopback_availability_reason()


# ---------- device enumeration -------------------------------------------------


def test_list_mic_devices_returns_empty_when_unavailable(monkeypatch):
    monkeypatch.setattr(rec, "mic_available", lambda: False)
    assert rec.list_mic_devices() == []


def test_list_mic_devices_filters_zero_input_channels(monkeypatch):
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = lambda: [  # type: ignore[attr-defined]
        {"name": "Microphone", "hostapi": 0, "max_input_channels": 2,
         "default_samplerate": 48000.0},
        {"name": "Speakers", "hostapi": 0, "max_input_channels": 0,
         "default_samplerate": 48000.0},
        {"name": "USB Mic", "hostapi": 0, "max_input_channels": 1,
         "default_samplerate": 44100.0},
    ]
    fake_sd.query_hostapis = lambda index: {"name": "MME"}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    devices = rec.list_mic_devices()
    assert len(devices) == 2
    assert all(d.max_input_channels > 0 for d in devices)
    names = {d.name for d in devices}
    assert "Microphone" in names
    assert "USB Mic" in names
    assert "Speakers" not in names


def test_list_mic_devices_skips_one_malformed_entry_not_the_whole_list(monkeypatch):
    """Found by an adversarial review (2026-09-22): a driver reporting
    None for a numeric field (seen on hot-unplug/virtual-cable devices)
    used to raise inside the loop and wipe out every working device via
    the whole-function except -> []."""
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    fake_sd = types.ModuleType("sounddevice")
    fake_sd.query_devices = lambda: [  # type: ignore[attr-defined]
        {"name": "Microphone", "hostapi": 0, "max_input_channels": 2,
         "default_samplerate": 48000.0},
        {"name": "Virtual Cable", "hostapi": 0, "max_input_channels": 2,
         "default_samplerate": None},  # malformed: float(None) raises
        {"name": "USB Mic", "hostapi": 0, "max_input_channels": 1,
         "default_samplerate": 44100.0},
    ]
    fake_sd.query_hostapis = lambda index: {"name": "MME"}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    devices = rec.list_mic_devices()
    names = {d.name for d in devices}
    assert names == {"Microphone", "USB Mic"}


# ---------- Recorder dataclass -------------------------------------------------


def test_recorder_start_raises_when_mic_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(rec, "mic_available", lambda: False)
    r = rec.Recorder(output_path=str(tmp_path / "out.wav"), mode="mic")
    with pytest.raises(rec.RecorderUnavailable):
        r.start()


def test_recorder_unknown_mode_raises(tmp_path):
    r = rec.Recorder(output_path=str(tmp_path / "out.wav"), mode="nonsense")
    with pytest.raises(ValueError):
        r.start()


def test_recorder_stop_writes_wav_even_with_no_frames(tmp_path):
    out = tmp_path / "empty.wav"
    r = rec.Recorder(output_path=str(out), mode="mic")
    # Don't actually start the recorder — just call stop().
    # _finalize_wav must still write a valid (zero-frame) WAV.
    r.stop()
    assert out.exists()
    with wave.open(str(out), "rb") as wf:
        assert wf.getframerate() == rec.SAMPLE_RATE
        assert wf.getsampwidth() == rec.SAMPLE_WIDTH_BYTES
        assert wf.getnchannels() == rec.CHANNELS
        assert wf.getnframes() == 0


def test_recorder_finalize_writes_captured_frames(tmp_path):
    out = tmp_path / "captured.wav"
    r = rec.Recorder(output_path=str(out), mode="mic")
    # Inject some fake frames as if the mic loop captured them.
    r._frames.append(b"\x00\x01" * 1024)
    r._frames.append(b"\x00\x01" * 1024)
    r._finalize_wav()
    with wave.open(str(out), "rb") as wf:
        # 2 * 1024 frames of 2 bytes each — 2048 frames total.
        assert wf.getnframes() == 2048


def test_recorder_streams_to_wav_without_buffering(tmp_path, monkeypatch):
    """Regression (P2-6): real capture must stream straight to disk, not
    accumulate every block in an in-memory list (which OOMs on a
    multi-hour recording)."""
    out = tmp_path / "stream.wav"
    r = rec.Recorder(output_path=str(out), mode="mic")
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    block = b"\x01\x02" * 512  # 1024 bytes = 512 int16 mono frames

    calls = {"n": 0}

    class _FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            calls["n"] += 1
            if calls["n"] >= 4:
                r._stop_event.set()  # end the loop after a few blocks
            return (block, False)

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawInputStream = lambda **kw: _FakeStream()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    r._mic_loop()  # run synchronously for determinism

    assert r._wrote_wave is True
    assert r._frames == [], "frames must NOT be buffered in memory during capture"
    with wave.open(str(out), "rb") as wf:
        assert wf.getnframes() > 0
        assert wf.getnchannels() == rec.CHANNELS
        assert wf.getsampwidth() == rec.SAMPLE_WIDTH_BYTES


@pytest.mark.parametrize("delay, overflow, expected", [
    (0.064, False, False), (20.0, False, True), (0.064, True, True),
])
def test_capture_gap_is_advisory_and_preserves_samples(tmp_path, monkeypatch, delay, overflow, expected):
    out = tmp_path / "take.wav"
    recorder = rec.Recorder(str(out))
    clock = [100.0]
    monkeypatch.setattr(rec, "time", types.SimpleNamespace(time=lambda: clock[0]))

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, count):
            clock[0] += delay
            recorder._stop_event.set()
            return b"\x01\x02" * count, overflow

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        RawInputStream=lambda **kw: Stream()))
    recorder._mic_loop()
    clock[0] += 300  # time after Stop does not count
    assert recorder.gap_detected is expected
    assert recorder.last_error is None
    with wave.open(str(out), "rb") as wf:
        assert wf.readframes(1024) == b"\x01\x02" * 1024


@pytest.mark.parametrize("during", ["probe", "read", "between"])
def test_voice_sample_does_not_record_after_suspend(tmp_path, monkeypatch, during):
    out = tmp_path / "limited.wav"
    recorder = rec.Recorder(str(out), max_mic_seconds=6, session_owns_sleep=True)
    wall = [100.0]
    monkeypatch.setattr(rec, "time", types.SimpleNamespace(time=lambda: wall[0], monotonic=lambda: 10.0))
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    reads, opened = [], []

    def probe(*args, **kwargs):
        if during == "probe":
            wall[0] += 60
        return dict(index=0, hostapi=0, max_input_channels=1)

    class Stream:
        def __enter__(self):
            opened.append(True)
            return self

        def __exit__(self, *args):
            pass

        def read(self, count):
            reads.append(count)
            if len(reads) == 2 and during == "read":
                wall[0] += 60
            return (b"AB" if len(reads) == 1 else b"CD") * count, False

    if during == "between":
        recorder.on_frames = lambda *_: wall.__setitem__(0, wall[0] + 60)
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        query_devices=probe, query_hostapis=lambda i: dict(name="MME"),
        RawInputStream=lambda **kw: Stream()))
    recorder.start()
    recorder._thread.join(timeout=HANG_TIMEOUT)
    recorder.stop()
    assert not recorder.is_running()
    assert recorder.gap_detected
    assert len(reads) == {"probe": 0, "read": 2, "between": 1}[during]
    assert bool(opened) == (during != "probe")
    with wave.open(str(out), "rb") as wf:
        assert wf.readframes(100000) == (b"" if during == "probe" else b"AB" * 1024)


def test_slow_microphone_close_is_not_a_recording_gap(tmp_path, monkeypatch):
    recorder = rec.Recorder(str(tmp_path / "close.wav"))
    wall = [100.0]
    monkeypatch.setattr(rec, "time", types.SimpleNamespace(time=lambda: wall[0]))

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            wall[0] += 30

        def read(self, count):
            recorder._stop_event.set()
            return b"AB" * count, False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        RawInputStream=lambda **kw: Stream()))
    recorder._mic_loop()
    assert not recorder.gap_detected
    assert recorder.last_error is None


def test_silent_loopback_polls_and_stalled_read(tmp_path, monkeypatch):
    recorder = rec.Recorder(str(tmp_path / "system.wav"), mode="loopback")
    clock = [100.0]
    monkeypatch.setattr(rec, "time", types.SimpleNamespace(time=lambda: clock[0]))
    for _ in range(1000):
        recorder._capture_tick()
        clock[0] += 0.01
    assert not recorder.gap_detected
    clock[0] += 30
    assert recorder.gap_detected  # still blocked on wake
    recorder._capture_tick()
    assert recorder.gap_detected


def test_mic_loop_uses_the_stream_negotiated_rate_not_the_request(tmp_path, monkeypatch):
    """Found by an adversarial review (2026-09-22): the requested rate is
    a hint, not a guarantee -- a fixed-rate device can silently open at
    a different rate. The WAV header and the live tap must reflect what
    was actually negotiated, not the request."""
    out = tmp_path / "rate.wav"
    r = rec.Recorder(output_path=str(out), mode="mic", sample_rate=16_000)
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    seen_rates: list[int] = []
    r.on_frames = lambda pcm, rate: seen_rates.append(rate)
    block = b"\x01\x02" * 512

    class _FakeStream:
        samplerate = 48_000  # negotiated a different rate than requested

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            r._stop_event.set()
            return (block, False)

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawInputStream = lambda **kw: _FakeStream()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    r._mic_loop()

    assert seen_rates == [48_000], "on_meter got the requested rate, not the real one"
    with wave.open(str(out), "rb") as wf:
        assert wf.getframerate() == 48_000, "WAV header still claims the requested rate"
    assert r.sample_rate == 16_000, "the capture thread must not mutate the requested rate"


def test_stop_survives_a_finalize_failure(tmp_path, monkeypatch):
    """Found by the same review: stop()'s own docstring promises it
    always returns a path; an unwritable output location used to make
    the unguarded _finalize_wav() call raise out of stop() instead."""
    out = tmp_path / "readonly" / "out.wav"
    r = rec.Recorder(output_path=str(out), mode="mic")

    def boom():
        raise OSError("disk full")

    monkeypatch.setattr(r, "_finalize_wav", boom)
    path = r.stop()
    assert path == str(out)
    assert r.last_error and "disk full" in r.last_error


def test_recorder_duration_seconds_after_stop():
    r = rec.Recorder(output_path="/tmp/x.wav", mode="mic")
    r._started_at = 100.0
    r._stopped_at = 105.5
    assert r.duration_seconds() == pytest.approx(5.5, abs=1e-3)


# ---------- mono downmix -------------------------------------------------------


def test_downmix_to_mono_passthrough_for_single_channel():
    data = b"\x00\x01\x02\x03"
    assert rec._downmix_to_mono_int16(data, 1) == data


def test_downmix_to_mono_averages_stereo_with_numpy():
    pytest.importorskip("numpy")
    import numpy as np
    stereo = np.array([[100, 200], [300, 400], [-100, 100]], dtype=np.int16)
    data = stereo.tobytes()
    mono = rec._downmix_to_mono_int16(data, 2)
    expected = np.array([150, 350, 0], dtype=np.int16).tobytes()
    assert mono == expected


def test_downmix_without_numpy_drops_a_trailing_partial_frame(monkeypatch):
    """Found by an adversarial review (2026-09-22): the pure-Python
    fallback's guard was `len(f) >= SAMPLE_WIDTH_BYTES` (one channel's
    worth) instead of a full frame across all channels -- a short read
    ending mid-frame fabricated a phantom sample from a stub instead of
    dropping it, the same way the numpy path already does."""
    monkeypatch.setitem(sys.modules, "numpy", None)  # force the no-numpy path
    channels = 6
    # 2 full 6-channel frames (12 bytes each) + a 2-byte stub of a 3rd.
    frame1 = bytes(range(0, 12))
    frame2 = bytes(range(12, 24))
    stub = bytes([99, 99])
    data = frame1 + frame2 + stub
    mono = rec._downmix_to_mono_int16(data, channels)
    # Only the two complete frames may contribute a sample; the stub
    # must be dropped, not turned into a fabricated third sample.
    assert len(mono) == 2 * rec.SAMPLE_WIDTH_BYTES
    # Half of each front channel, 0.7071 of the centre, 0.3536 of the other three.
    assert mono == (3873).to_bytes(2, "little") + (12409).to_bytes(2, "little")


def test_downmix_handles_partial_trailing_frame(monkeypatch):
    pytest.importorskip("numpy")
    import numpy as np
    # 5 samples can't reshape to (?, 2). Function must trim instead of crashing.
    data = np.array([10, 20, 30, 40, 50], dtype=np.int16).tobytes()
    mono = rec._downmix_to_mono_int16(data, 2)
    # First two frames are (10,20)->15 and (30,40)->35; the lone 50 is dropped.
    expected = np.array([15, 35], dtype=np.int16).tobytes()
    assert mono == expected
