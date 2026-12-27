"""Computer sound keeps recording when Windows plays through another device."""
import sys
import threading
import types
import wave

import pytest

from core import live
from core import recorder as rec
from tests.timing import HANG_TIMEOUT


class Speakers:
    """A fake PortAudio. ``devices`` maps an endpoint to (rate, channels)."""

    def __init__(self, monkeypatch, devices, default):
        self.devices, self.default = devices, default
        self.streams = []
        self.instances = 0
        self.broken = False
        outer = self

        class Audio:
            def __enter__(self):
                outer.instances += 1
                assert outer.instances == 1, "a second instance would keep the old device list"
                self.default = outer.default  # PortAudio lists the devices once, when it starts
                return self

            def __exit__(self, *args):
                outer.instances -= 1

            def get_default_wasapi_loopback(self):
                if outer.broken or not self.default:
                    raise OSError("no output device")
                rate, channels = outer.devices[self.default]
                return {"index": 0, "defaultSampleRate": rate, "maxInputChannels": channels}

            def open(self, *, rate, channels, **kwargs):
                stream = Stream(self.default, rate, channels)
                stream.capacity = kwargs["frames_per_buffer"]
                outer.streams.append(stream)
                return stream

        monkeypatch.setitem(sys.modules, "pyaudiowpatch", types.SimpleNamespace(PyAudio=Audio, paInt16=8))
        monkeypatch.setattr(rec, "loopback_available", lambda: True)
        monkeypatch.setattr(rec, "_default_output", lambda: self.default, raising=False)
        monkeypatch.setattr(rec, "_OUTPUT_PROBE_S", 0., raising=False)
        monkeypatch.setattr(rec, "_REOPEN_WAIT_S", 0.001, raising=False)

    def wait_open(self, name, count=1):
        assert wait(lambda: len(self.streams) >= count and self.streams[-1].name == name)
        return self.streams[-1]


class Stream:
    def __init__(self, name, rate, channels):
        self.name, self.rate, self.channels = name, rate, channels
        self.waiting = 0
        self.failure = None
        self.closed = False
        self.taken = threading.Event()

    def play(self, seconds):
        self.taken.clear()
        self.waiting = round(seconds * self.rate)
        assert self.taken.wait(HANG_TIMEOUT)

    def get_read_available(self):
        if isinstance(self.failure, Exception):
            raise self.failure
        return self.waiting if self.failure is None else self.failure

    def read(self, frames, **kwargs):
        self.waiting -= frames
        data = (8000).to_bytes(2, "little") * self.channels * frames
        if not self.waiting:
            self.taken.set()
        return data

    def stop_stream(self):
        pass

    def close(self):
        self.closed = True


def wait(check):
    pause = threading.Event()
    for _ in range(int(HANG_TIMEOUT / .01)):
        if check():
            return True
        pause.wait(.01)
    return False


def _session(tmp_path):
    return live.LiveSession(lambda path: "heard", str(tmp_path / "live" / "one"),
                            mode="loopback", keep_recording=True)


@pytest.mark.parametrize("tail", ["queued", "silent", "unplugged", "oversized", "shrunk", "overrun"])
def test_stop_while_writing_never_chases_new_samples(tmp_path, monkeypatch, tail):
    speakers = Speakers(monkeypatch, {"speakers": (48000, 2)}, "speakers")
    writing, release = threading.Event(), threading.Event()
    flush = rec._flush_to_disk

    def slow(file):
        writing.set()
        assert release.wait(HANG_TIMEOUT)
        flush(file)

    monkeypatch.setattr(rec, "_flush_to_disk", slow)
    session = _session(tmp_path)
    session.start()
    device = session._recorder
    stopper = threading.Thread(target=session.stop, daemon=True)
    try:
        stream = speakers.wait_open("speakers")
        stream.waiting = 1024
        assert writing.wait(HANG_TIMEOUT)
        before = {"silent": 0, "oversized": 10**9}.get(tail, 15360)
        stream.waiting = before
        if tail == "unplugged":
            stream.failure = OSError("device gone")
        stopper.start()
        assert device._stop_event.wait(HANG_TIMEOUT)
        if tail == "shrunk":
            stream.waiting = 0
        if tail == "overrun":
            read = stream.read

            def lost(frames, exception_on_overflow=False):
                if exception_on_overflow:
                    raise OSError("input overflow")
                return read(frames)

            stream.read = lost
        stream.waiting += 768  # a new conversation after the Stop boundary
    finally:
        release.set()
        stopper.join(HANG_TIMEOUT)
    assert not stopper.is_alive()
    assert session.gap_detected is (tail not in {"queued", "silent"})
    with wave.open(session.finish_recording(), "rb") as audio:
        saved = 1024 + (before if tail == "queued" else 0)
        assert audio.readframes(audio.getnframes()) == (8000).to_bytes(2, "little") * saved
    assert stream.waiting == (0 if tail == "shrunk" else before) + 768 - (saved - 1024)


def test_stop_cannot_wait_for_a_wedged_availability_poll(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"speakers": (48000, 2)}, "speakers")
    polling, release = threading.Event(), threading.Event()
    session = _session(tmp_path)
    session.start()
    device = session._recorder
    stream = speakers.wait_open("speakers")

    def poll():
        polling.set()
        assert release.wait(HANG_TIMEOUT)
        return 48

    stream.get_read_available = poll
    stopper = threading.Thread(target=session.stop, daemon=True)
    try:
        assert polling.wait(HANG_TIMEOUT)
        stopper.start()
        assert device._stop_event.wait(HANG_TIMEOUT / 2)
    finally:
        release.set()
        stopper.join(HANG_TIMEOUT)
    assert session.gap_detected
    assert stream.waiting == 0


@pytest.mark.parametrize("tail, saved", [
    ("complete", 4096), ("refilling", 4096), ("unplugged", 1024), ("short", 1024),
    ("oversized", 4 * rec._LOOPBACK_BUFFER),
])
def test_output_change_drains_one_readable_snapshot(tmp_path, monkeypatch, tail, saved):
    speakers = Speakers(monkeypatch, {"usb": (16000, 2), "headset": (16000, 1)}, "usb")

    def change_output():
        # Change at the probe itself, before the first read of the old stream.
        if speakers.streams and speakers.default == "usb":
            old = speakers.streams[0]
            old.waiting = saved + 1 if tail == "oversized" else 4096
            read = old.read

            def during_switch(frames, **kwargs):
                if old.waiting == 3072:
                    if tail == "unplugged":
                        raise OSError("device lost mid-drain")
                    if tail == "short":
                        return b""
                data = read(frames, **kwargs)
                if tail == "refilling":
                    old.waiting += frames
                if tail == "oversized" and old.waiting == 1:
                    old.failure = -9999  # It vanishes before the final probe.
                return data

            old.read = during_switch
            speakers.default = "headset"
        return speakers.default

    monkeypatch.setattr(rec, "_default_output", change_output)
    session = _session(tmp_path)
    session.start()
    try:
        speakers.wait_open("headset", 2).play(1024 / 16000)
        assert speakers.streams[0].closed
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    assert session.last_error is None
    assert session.gap_detected is (tail != "complete")
    with wave.open(session.finish_recording(), "rb") as audio:
        assert audio.getnframes() == saved + 1024


def test_live_follows_the_new_output_in_one_recording(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"speakers": (48000, 2), "headset": (16000, 1)}, "speakers")
    session = _session(tmp_path)
    session.start()
    try:
        speakers.wait_open("speakers").play(3)
        speakers.default = "headset"
        speakers.wait_open("headset", 2).play(3)
        assert speakers.streams[0].closed
        assert session.capture_error() == ""
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    assert session.last_error is None
    events = [e for e in session.drain_events() if e.kind == "text"]
    # Six seconds of sound: the second device's audio follows the first on one clock.
    assert events[-1].end == pytest.approx(6, abs=.05)
    with wave.open(session.finish_recording(), "rb") as audio:
        assert audio.getframerate() == 48000
        assert audio.getnframes() / 48000 == pytest.approx(6, abs=.01)


@pytest.mark.parametrize("failure", [OSError("unplugged"), -9999])
def test_an_unplugged_output_moves_to_the_next_one(tmp_path, monkeypatch, failure):
    # PortAudio reports a lost device as a negative frame count, not as an exception.
    speakers = Speakers(monkeypatch, {"usb": (44100, 2), "speakers": (48000, 2)}, "usb")
    session = _session(tmp_path)
    session.start()
    try:
        first = speakers.wait_open("usb")
        first.play(3)
        speakers.default = "speakers"
        first.failure = failure
        speakers.wait_open("speakers", 2).play(3)
        assert session.capture_error() == ""
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    assert session.last_error is None


def test_a_new_format_on_the_same_output_reopens_it(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"headset": (48000, 2)}, "headset")
    session = _session(tmp_path)
    session.start()
    try:
        first = speakers.wait_open("headset")
        first.play(3)
        speakers.devices["headset"] = (16000, 1)
        first.failure = -9999
        speakers.wait_open("headset", 2).play(3)
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    assert session.last_error is None


@pytest.mark.parametrize("failure", [OSError("unplugged"), -9999])
def test_no_output_left_stops_visibly_and_keeps_the_recording(tmp_path, monkeypatch, failure):
    speakers = Speakers(monkeypatch, {"usb": (48000, 2)}, "usb")
    session = _session(tmp_path)
    session.keep_recording = False
    session.start()
    try:
        first = speakers.wait_open("usb")
        first.play(3)
        speakers.broken = True
        first.failure = failure
        assert wait(lambda: not session.is_running())
        assert session.capture_error()
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    session.transcript_saved = True
    with wave.open(session.finish_recording(), "rb") as audio:
        assert audio.getnframes() == 3 * 48000


def test_stop_works_while_no_output_can_be_opened(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"usb": (48000, 2)}, "usb")
    monkeypatch.setattr(rec, "_REOPEN_WAIT_S", HANG_TIMEOUT, raising=False)
    session = _session(tmp_path)
    session.start()
    first = speakers.wait_open("usb")
    first.play(3)
    speakers.broken = True
    first.failure = -9999
    assert wait(lambda: first.closed)
    session.stop(timeout=HANG_TIMEOUT)
    assert not session.is_running()
    assert session.last_error is None


def test_loopback_buffers_scheduling_stalls_without_waiting_for_full_buffer(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"speakers": (48000, 2)}, "speakers")
    session = _session(tmp_path)
    session.start()
    try:
        stream = speakers.wait_open("speakers")
        stream.play(.005)
        assert stream.capacity >= 48000
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    with wave.open(session.finish_recording(), "rb") as audio:
        assert audio.getnframes() == 240


def test_wasapi_warns_when_a_busy_reader_outlasts_its_buffer(tmp_path, monkeypatch):
    speakers = Speakers(monkeypatch, {"speakers": (48000, 2)}, "speakers")
    session = _session(tmp_path)
    session.start()
    try:
        stream = speakers.wait_open("speakers")
        stream.play(.01)
        threading.Event().wait(.24)  # Idle output, regular polling.
        assert not session.gap_detected
        read = stream.read

        def stalled(*args, **kwargs):
            threading.Event().wait(.24)
            return read(*args, **kwargs)

        stream.read = stalled
        stream.play(.01)
        assert wait(lambda: session.gap_detected)
    finally:
        session.stop(timeout=HANG_TIMEOUT)


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_output_change_keeps_last_sample_interval(tmp_path, monkeypatch, rate):
    speakers = Speakers(monkeypatch, {"usb": (48000, 1), "headset": (rate, 1)}, "usb")
    session = _session(tmp_path)
    session.start()
    try:
        speakers.wait_open("usb").play(.25)
        speakers.default = "headset"
        speakers.wait_open("headset", 2).play(.25)
    finally:
        session.stop(timeout=HANG_TIMEOUT)
    with wave.open(session.finish_recording(), "rb") as audio:
        assert audio.getframerate() == 48000
        assert audio.readframes(24001) == (8000).to_bytes(2, "little") * 24000
    assert session.elapsed() == .5


@pytest.mark.parametrize("delay_before_stop", [False, True])
def test_only_time_before_stop_counts_toward_playback_stall(tmp_path, monkeypatch, delay_before_stop):
    from tests.core.test_loopback_idle_stop import Loopback, install
    import time

    stream = Loopback()
    stream.available = [240, 120, 120]
    install(monkeypatch, stream)
    monkeypatch.setattr(rec, "_default_output", lambda: None)
    now = [10.]
    monkeypatch.setattr(rec, "time", types.SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    monkeypatch.setattr(rec, "monotonic", lambda: now[0])
    take = rec.Recorder(str(tmp_path / "take.wav"), mode="loopback")

    def sink(*_):
        if not take._stop_event.is_set():
            now[0] += .25 if delay_before_stop else 0.
            take.request_stop()
            now[0] += .25  # Slow disk after the queue was frozen.

    take.on_frames = sink
    take._loopback_loop()
    with wave.open(take.stop()) as audio:
        assert audio.readframes(361) == b"\x02\x00" * 360
    assert take.gap_detected == delay_before_stop
