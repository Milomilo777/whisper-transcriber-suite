"""Reject host APIs whose PortAudio blocking capture is unimplemented."""
from __future__ import annotations

import sys
import types
import wave

import pytest

from core import recorder as rec

from tests.timing import HANG_TIMEOUT


class DeviceBackend:
    """Device indices deliberately differ from reordered host indices."""

    def __init__(self, monkeypatch, default_input=5):
        self.hosts = ["Windows WDM-KS", "Windows WASAPI", "Windows DirectSound", "MME"]
        self.devices = [
            self.info("Output only", 3, channels=0),
            self.info("MME input A", 3),
            self.info("DirectSound input A", 2),
            self.info("WASAPI output only", 1, channels=0),
            self.info("WDM input A", 0),
            self.info("WASAPI input A", 1),
            self.info("MME input B", 3),
            self.info("DirectSound input B", 2),
            self.info("WASAPI input B", 1),
            self.info("WDM input B", 0),
        ]
        self.default_input = default_input
        self.device_errors = {}
        self.host_errors = {}
        self.enumeration_error = None
        self.opened = []
        self.queried = []
        self.allow_stream = False
        self.native_fallback = False
        self.actual_rate = 48_000
        self.recorder = None
        self.block = b"\x12\x00" * 1024
        fake = types.ModuleType("sounddevice")
        fake.default = types.SimpleNamespace(device=(default_input, 0))  # type: ignore[attr-defined]
        fake.query_devices = self.query_devices  # type: ignore[attr-defined]
        fake.query_hostapis = self.query_hostapis  # type: ignore[attr-defined]
        fake.RawInputStream = self.open_stream  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "sounddevice", fake)

    @staticmethod
    def info(name, hostapi, channels=2):
        return {"name": name, "hostapi": hostapi, "max_input_channels": channels, "default_samplerate": 48_000.0}

    def query_devices(self, device=None, kind=None):
        self.queried.append((device, kind))
        if device is None and kind is None:
            if self.enumeration_error:
                raise self.enumeration_error
            return [dict(info) for info in self.devices]
        index = self.default_input if device is None and kind == "input" else device
        if index in self.device_errors:
            raise self.device_errors[index]
        return {**self.devices[index], "index": index}

    def query_hostapis(self, index=None):
        if index is None:
            return [{"name": name} for name in self.hosts]
        if index in self.host_errors:
            raise self.host_errors[index]
        return {"name": self.hosts[index]}

    def open_stream(self, **kwargs):
        self.opened.append(dict(kwargs))
        if not self.allow_stream:
            raise RuntimeError("Guard must reject this selection before stream open")
        selected = kwargs.get("device")
        if selected is None:
            selected = self.default_input
        assert selected in (5, 6)
        if self.native_fallback and kwargs["samplerate"] != 48_000:
            raise OSError("Invalid sample rate")
        backend = self

        class Stream:
            samplerate = backend.actual_rate

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, frames):
                assert backend.recorder is not None
                backend.recorder._stop_event.set()
                return backend.block, False

        return Stream()


def _assert_refused_without_mutation(tmp_path, backend, index):
    output = tmp_path / "existing.wav"
    with wave.open(str(output), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\x01\x02" * 512)
    original = output.read_bytes()
    recorder = rec.Recorder(str(output), device_index=index)
    backend.recorder = recorder
    error = None
    try:
        recorder.start()
    except Exception as exc:
        error = exc
    finally:
        if recorder._thread is not None:
            recorder._thread.join(timeout=HANG_TIMEOUT)
        before_stop = output.read_bytes()
        recorder.stop()
        first_stop = output.read_bytes()
        recorder.stop()
        second_stop = output.read_bytes()
    assert isinstance(error, rec.RecorderUnavailable), "Reject before creating a capture thread"
    assert str(error).strip()
    assert not backend.opened, "Never choose another microphone or open the refused one"
    assert not recorder.is_running()
    assert (before_stop, first_stop, second_stop) == (original, original, original)
    return str(error)


def test_picker_omits_unimplemented_blocking_capture_hosts(monkeypatch):
    DeviceBackend(monkeypatch)
    assert [device.index for device in rec.list_mic_devices()] == [1, 5, 6, 8]


@pytest.mark.parametrize("index", [2, 4, 7, 9])
def test_unsupported_selection_fails_before_open_or_output_write(tmp_path, monkeypatch, index):
    backend = DeviceBackend(monkeypatch)
    message = _assert_refused_without_mutation(tmp_path, backend, index)
    assert "WASAPI" in message or "MME" in message


@pytest.mark.parametrize("default_input", [4, 7])
def test_unsupported_actual_input_default_is_refused(tmp_path, monkeypatch, default_input):
    backend = DeviceBackend(monkeypatch, default_input=default_input)
    _assert_refused_without_mutation(tmp_path, backend, None)


@pytest.mark.parametrize("index", [0, 3])
def test_output_only_entry_is_not_an_input_selection(tmp_path, monkeypatch, index):
    backend = DeviceBackend(monkeypatch)
    _assert_refused_without_mutation(tmp_path, backend, index)


def test_hotplug_requeries_a_previously_supported_selection(tmp_path, monkeypatch):
    backend = DeviceBackend(monkeypatch)
    assert any(device.index == 5 for device in rec.list_mic_devices())
    backend.devices[5]["hostapi"] = 2
    _assert_refused_without_mutation(tmp_path, backend, 5)


@pytest.mark.parametrize("failure", ["device-query", "missing-host", "invalid-host", "host-index-type", "host-query", "empty-host-name", "missing-host-name"])
def test_unverifiable_selection_is_refused_without_another_microphone(tmp_path, monkeypatch, failure):
    backend = DeviceBackend(monkeypatch)
    if failure == "device-query":
        backend.device_errors[5] = OSError("Input query failed after unplug")
    elif failure == "missing-host":
        backend.devices[5].pop("hostapi")
    elif failure == "invalid-host":
        backend.devices[5]["hostapi"] = 99
    elif failure == "host-index-type":
        backend.devices[5]["hostapi"] = "not-an-index"
    elif failure == "host-query":
        backend.host_errors[1] = OSError("Host API query failed")
    elif failure == "missing-host-name":
        backend.hosts[1] = None
    else:
        backend.hosts[1] = ""
    _assert_refused_without_mutation(tmp_path, backend, 5)


def test_one_malformed_entry_does_not_hide_other_valid_inputs(monkeypatch):
    backend = DeviceBackend(monkeypatch)
    backend.devices[5].pop("hostapi")
    backend.devices.append({"name": "Malformed", "max_input_channels": None, "default_samplerate": None, "hostapi": 3})
    backend.devices.append(backend.info("Later valid MME input", 3))
    assert [device.index for device in rec.list_mic_devices()] == [1, 6, 8, 11]


def test_failed_host_query_does_not_hide_other_hosts(monkeypatch):
    backend = DeviceBackend(monkeypatch)
    backend.host_errors[1] = OSError("WASAPI metadata unavailable")
    assert [device.index for device in rec.list_mic_devices()] == [1, 6]


def test_failed_enumeration_is_empty_without_opening_a_stream(monkeypatch):
    backend = DeviceBackend(monkeypatch)
    backend.enumeration_error = OSError("Device list unavailable")
    assert rec.list_mic_devices() == []
    assert not backend.opened


@pytest.mark.parametrize("index,native_fallback,actual_rate", [(6, False, 44_100), (5, True, 48_000), (None, True, 48_000)], ids=["mme-negotiated", "wasapi-native", "actual-input-default"])
def test_supported_capture_preserves_negotiated_rate_and_live_tap(tmp_path, monkeypatch, index, native_fallback, actual_rate):
    backend = DeviceBackend(monkeypatch)
    backend.allow_stream = True
    backend.native_fallback = native_fallback
    backend.actual_rate = actual_rate
    output = tmp_path / "new.wav"
    taps = []
    recorder = rec.Recorder(str(output), device_index=index, sample_rate=16_000, on_frames=lambda pcm, rate: taps.append((pcm, rate)))
    backend.recorder = recorder
    recorder.start()
    assert recorder._thread is not None
    recorder._thread.join(timeout=HANG_TIMEOUT)
    recorder.stop()
    assert not recorder.is_running()
    assert recorder.last_error is None
    assert recorder.sample_rate == 16_000
    assert taps == [(backend.block, actual_rate)]
    expected_rates = [16_000, 48_000] if native_fallback else [16_000]
    assert [call["samplerate"] for call in backend.opened] == expected_rates
    assert all((backend.default_input if call.get("device") is None else call["device"]) == (5 if index is None else index) for call in backend.opened)
    with wave.open(str(output), "rb") as wav:
        assert wav.getframerate() == actual_rate
        assert wav.getnchannels() == 1
        assert wav.readframes(wav.getnframes()) == backend.block


@pytest.mark.parametrize("device,live,reject", [(6, True, False), (6, True, True), (6, False, False), (5, True, False)])
def test_only_live_mme_requests_extra_buffering(tmp_path, monkeypatch, device, live, reject):
    backend = DeviceBackend(monkeypatch)
    backend.allow_stream = True
    attempts = []

    def open_stream(**kw):
        attempts.append((kw["device"], kw["blocksize"], kw.get("latency")))
        if reject and "latency" in kw:
            raise OSError("unsupported latency")
        return backend.open_stream(**kw)

    monkeypatch.setattr(sys.modules["sounddevice"], "RawInputStream", open_stream)
    tap = (lambda *_: None) if live else None
    recorder = rec.Recorder(str(tmp_path / "mic.wav"), device_index=device, on_frames=tap)
    backend.recorder = recorder
    recorder.start()
    recorder._thread.join(timeout=HANG_TIMEOUT)
    recorder.stop()
    assert recorder.last_error is None
    expected = [(device, 1024, 1.0 if live and device == 6 else None)]
    if reject:
        expected.append((device, 1024, None))
    assert attempts == expected


def test_changed_system_default_cannot_switch_capture_or_native_rate_retry(tmp_path, monkeypatch):
    backend = DeviceBackend(monkeypatch)
    backend.allow_stream = True
    backend.native_fallback = True
    query = backend.query_devices

    def query_then_change_default(device=None, kind=None):
        info = query(device, kind)
        if device is None and kind == "input":
            backend.default_input = 7  # now an unsupported DirectSound input
        return info

    sys.modules["sounddevice"].query_devices = query_then_change_default
    recorder = rec.Recorder(str(tmp_path / "pinned.wav"))
    backend.recorder = recorder
    recorder.start()
    recorder._thread.join(timeout=HANG_TIMEOUT)
    recorder.stop()
    assert recorder.last_error is None
    assert [call["device"] for call in backend.opened] == [5, 5]
    asked = [question for question in backend.queried if question != (None, None)]  # Linux reads the list first
    assert asked[0] == (None, "input")
    assert any(device == 5 for device, kind in asked[1:])
    assert recorder.device_index is None  # user preference remains the default


@pytest.mark.parametrize("host", ["Core Audio", "ALSA", "PulseAudio"])
def test_other_platform_hosts_are_not_excluded(monkeypatch, host):
    backend = DeviceBackend(monkeypatch)
    backend.hosts[1] = host
    assert [device.index for device in rec.list_mic_devices()] == [1, 5, 6, 8]


@pytest.mark.parametrize("index", [None, True, -1, "5"])
def test_unverifiable_resolved_input_index_is_refused(tmp_path, monkeypatch, index):
    backend = DeviceBackend(monkeypatch)
    query = backend.query_devices

    def invalid_index(device=None, kind=None):
        return {**query(device, kind), "index": index}

    sys.modules["sounddevice"].query_devices = invalid_index
    _assert_refused_without_mutation(tmp_path, backend, 5)


def _hotplug_backend(monkeypatch):
    backend = DeviceBackend(monkeypatch, default_input=-1)
    backend.device_errors[-1] = RuntimeError("Error querying device -1")
    sd = sys.modules["sounddevice"]
    calls = []

    def initialize():
        calls.append("init")
        backend.default_input = 5

    monkeypatch.setattr(sd, "_initialize", initialize, raising=False)
    monkeypatch.setattr(sd, "_terminate", lambda: calls.append("term"), raising=False)
    return backend, calls


def test_start_rescans_missing_default_once(tmp_path, monkeypatch):
    backend, calls = _hotplug_backend(monkeypatch)
    from app.widgets import live_tab
    from unittest.mock import Mock

    app = Mock()
    app.live_device_var.get.return_value = "Default input device"
    app.live_device_keys = {}
    live_tab._apply_devices(app, [])
    backend.allow_stream = True
    take = backend.recorder = rec.Recorder(str(tmp_path / "take.wav"))
    take.start()
    take._thread.join(timeout=HANG_TIMEOUT)
    take.stop()
    assert calls == ["term", "init"]
    assert [stream["device"] for stream in backend.opened] == [5]
    live_tab._set_running(app, False)
    assert app.live_device_map["5: WASAPI input A"] == 5


@pytest.mark.parametrize("mode", ["mic", "loopback"])
def test_refresh_never_terminates_during_capture(tmp_path, monkeypatch, mode):
    import threading

    backend, calls = _hotplug_backend(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(rec, "loopback_available", lambda: True)
    take = rec.Recorder(str(tmp_path / "active.wav"), mode=mode, device_index=5)

    def hold():
        entered.set()
        release.wait(timeout=HANG_TIMEOUT)

    monkeypatch.setattr(take, f"_{mode}_loop", hold)
    take.start()
    try:
        assert entered.wait(timeout=HANG_TIMEOUT)
        take.stop(timeout=0)
        assert take.is_running()
        assert rec.rescan_mic_devices() is None
        with pytest.raises(rec.RecorderUnavailable):
            rec.Recorder(str(tmp_path / "second.wav")).start()
        assert calls == []
    finally:
        release.set()
        take.stop()
    rec.rescan_mic_devices()
    assert calls == ["term", "init"]


def test_refresh_follows_mic_by_name_and_host(monkeypatch):
    from app.widgets import live_tab
    from unittest.mock import Mock

    backend = DeviceBackend(monkeypatch)
    backend.devices[1]["name"] = backend.devices[5]["name"]
    label = ["Default input device"]
    app = types.SimpleNamespace(
        live_device_combo=Mock(),
        live_device_var=types.SimpleNamespace(get=lambda: label[0], set=lambda s: label.__setitem__(0, s)),
    )
    live_tab._apply_devices(app, live_tab._first_scan())
    label[0] = "5: WASAPI input A"
    backend.devices[5], backend.devices[8] = backend.devices[8], backend.devices[5]
    live_tab._apply_devices(app, live_tab._first_scan())
    assert live_tab._selected_device_index(app) == 8

    # Removing the chosen mic must not start capture on the default instead.
    backend.devices.pop(8)
    live_tab._apply_devices(app, live_tab._first_scan())
    assert label[0] == ""


def test_renumbered_input_never_opens_wrong_device(tmp_path, monkeypatch):
    backend = DeviceBackend(monkeypatch)
    take = rec.Recorder(str(tmp_path / "moved.wav"), device_index=5,
                        expected_mic=("WASAPI input B", "Windows WASAPI"))
    with pytest.raises(rec.RecorderUnavailable, match="changed"):
        take.start()
    assert not backend.opened


def test_still_no_default_stops_after_one_scan(tmp_path, monkeypatch):
    backend, calls = _hotplug_backend(monkeypatch)
    backend.device_errors[5] = RuntimeError("Still unavailable")
    with pytest.raises(rec.RecorderUnavailable, match="Still unavailable"):
        rec.Recorder(str(tmp_path / "nothing.wav")).start()
    assert calls == ["term", "init"]
    assert not backend.opened


def test_only_a_missing_default_input_names_the_sound_bridge(tmp_path, monkeypatch):
    backend, _calls = _hotplug_backend(monkeypatch)
    backend.device_errors[5] = RuntimeError("Still unavailable")
    monkeypatch.setattr(rec, "_sound_bridge_command", lambda: "sudo apt install pipewire-alsa")
    for chosen, command in ((None, "sudo apt install pipewire-alsa"), (5, "")):
        with pytest.raises(rec.RecorderUnavailable) as caught:
            rec.Recorder(str(tmp_path / "nothing.wav"), device_index=chosen).start()
        assert caught.value.install_command == command


def test_refresh_guards_stopped_but_unclosed_playback(monkeypatch):
    _, calls = _hotplug_backend(monkeypatch)
    stream = types.SimpleNamespace(active=False, closed=False)
    monkeypatch.setattr(sys.modules["sounddevice"], "get_stream", lambda: stream, raising=False)
    assert rec.rescan_mic_devices() is None
    assert calls == []
    stream.closed = True
    assert rec.rescan_mic_devices()
    assert calls == ["term", "init"]


def test_refresh_button_runs_once_off_tk_and_publishes_on_tk(monkeypatch):
    import threading
    from unittest.mock import Mock
    from app.widgets import live_tab

    polls = []
    entered = threading.Event()
    allow = threading.Event()
    worker = []
    label = ["Default input device"]
    app = types.SimpleNamespace(
        live_device_combo=Mock(), live_refresh_btn=Mock(), live_start_btn=Mock(), live_session=None,
        live_device_var=types.SimpleNamespace(get=lambda: label[0], set=lambda s: label.__setitem__(0, s)),
        after=lambda delay, fn: polls.append(fn),
    )
    app.live_start_btn.instate.return_value = False

    def scan():
        worker.append(threading.current_thread())
        entered.set()
        allow.wait(HANG_TIMEOUT)
        return [rec.InputDevice(4, "USB Mic", 1, 48000, "MME")]

    monkeypatch.setattr(rec, "rescan_mic_devices", scan)
    try:
        live_tab._rescan_devices(app)
        assert entered.wait(HANG_TIMEOUT)
        assert worker[0] is not threading.current_thread()
        live_tab._rescan_devices(app)
        assert len(polls) == 1
        app.live_start_btn.configure.assert_called_with(state="disabled")
    finally:
        allow.set()
    worker[0].join(HANG_TIMEOUT)
    app.live_device_combo.configure.assert_not_called()
    polls.pop()()
    assert app.live_device_map == {"4: USB Mic": 4}
    app.live_start_btn.configure.assert_called_with(state="normal")
    app.live_session = object()
    live_tab._rescan_devices(app)
    assert not polls and len(worker) == 1


@pytest.mark.parametrize("close_fails", [False, True])
def test_failed_stream_start_must_close_before_refresh(tmp_path, monkeypatch, close_fails):
    import threading

    _, calls = _hotplug_backend(monkeypatch)
    monkeypatch.setattr(rec, "_uncertain_stream", threading.Event())

    class Stream:
        closed = False

        def __enter__(self):
            raise OSError("Failed to start")

        def __exit__(self, *args):
            pytest.fail("Context was never entered")

        def close(self, ignore_errors=True):
            calls.append("close")
            if close_fails:
                if not ignore_errors:
                    raise OSError("Failed to close")
                return
            self.closed = True

    stream = Stream()
    monkeypatch.setattr(sys.modules["sounddevice"], "RawInputStream", lambda **kwargs: stream)
    take = rec.Recorder(str(tmp_path / "failed.wav"), device_index=5)
    take.start()
    take._thread.join(timeout=HANG_TIMEOUT)
    take.stop()
    assert "Failed to start" in take.last_error
    rec.rescan_mic_devices()
    assert calls == (["close"] if close_fails else ["close", "term", "init"])
