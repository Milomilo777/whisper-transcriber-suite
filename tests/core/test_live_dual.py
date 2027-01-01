"""Two real capture files, a virtual clock, no desktop or audio endpoints."""
import random
import threading
import wave
from pathlib import Path

import pytest

from core import live, recorder, recording_recovery
from core.live_dual import DualSession


class Device:
    def __init__(self, output_path, mode, on_frames, **kwargs):
        self.path, self.mode, self.send = output_path, mode, on_frames
        self.running = False
        self.last_error = None
        self.gap_detected = False
        self.file = None

    def start(self):
        self.running = True

    def is_running(self):
        return self.running

    def feed(self, block, rate=16000):
        if not self.file:
            self.file = recorder._CaptureWave(self.path, rate, self.reserved_output)
        self.file.writeframes(block)
        self.send(block, rate)

    def stop(self):
        self.running = False
        if self.file:
            self.file.close()


@pytest.fixture
def meeting(tmp_path, monkeypatch):
    devices = {}
    now = [0.]
    calls = []

    def factory(**kwargs):
        device = Device(**kwargs)
        devices[device.mode] = device
        return device

    def decode(path):
        with wave.open(path) as f:
            calls.append(f.readframes(f.getnframes()))
        return "hello"

    monkeypatch.setattr(recorder, "Recorder", factory)
    session = DualSession(decode, str(tmp_path / "live" / "meeting"), clock=lambda: now[0])
    yield session, devices, now, calls
    session.stop()
    session.transcript_saved = True
    session.finish_recording()


def words(session):
    return [ev for ev in session.drain_events(1000) if ev.kind == "text"]


@pytest.mark.parametrize("late", [True, False])
def test_paused_playback_releases_final_burst_before_stop(meeting, late):
    s, devices, now, calls = meeting
    s.start()
    for i in range(60):
        now[0] = (60 if late and i >= 48 else i + 1) * .02
        devices["loopback"].feed(b"CD" * 320)
    if late:
        assert len(s._tracks[1]._delayed) == 12
    for i in range(30):
        now[0] = 1.5 + (i + 1) * .1
        devices["mic"].feed(b"AB" * 1600 if i < 18 else bytes(3200))
    now[0] = 6.
    s._wake.set()
    deadline = threading.Event()
    # The journal counter advances before either event is enqueued.
    delivered = []
    for _ in range(100):
        delivered.extend(words(s))
        if len(delivered) >= 2:
            break
        deadline.wait(.02)
    assert [event.speaker for event in delivered] == ["Computer", "Me"]
    assert sum(block.count(b"CD") for block in calls) == 60 * 320
    assert not s._tracks[1]._delayed


@pytest.mark.parametrize("sides", [(), ("mic",), ("loopback",), ("mic", "loopback")])
def test_overlap_silence_long_speech_and_tail(meeting, sides):
    s, devices, now, calls = meeting
    s.start()
    for i in range(253):
        now[0] = 30 + (i + 1) / 10
        for name in reversed(sides):
            devices[name].feed((b'AB' if name == 'mic' else b'CD') * 1600)
    s.stop()
    lines = words(s)
    assert len(lines) == 3 * len(sides)
    assert [e.start for e in lines] == sorted(e.start for e in lines)
    if lines:
        assert lines[0].start == pytest.approx(30)
        assert Path(s.journal_path).read_text().splitlines() == [e.text for e in lines]
    for name in sides:
        token = b'AB' if name == 'mic' else b'CD'
        assert sum(p.count(token) for p in calls) == 253 * 1600
    assert not s.pending_chunks()


@pytest.mark.parametrize("side", ["mic", "loopback"])
@pytest.mark.parametrize("at_start", [False, True])
def test_one_failure_keeps_survivor(meeting, monkeypatch, side, at_start):
    s, devices, now, _ = meeting
    other = "mic" if side == "loopback" else "loopback"
    original = Device.start

    def start(device):
        if at_start and device.mode == side:
            raise OSError("unplugged")
        original(device)

    monkeypatch.setattr(Device, "start", start)
    s.start()
    if not at_start:
        devices[side].feed(b'AB' * 1600)
        devices[side].running = False
        devices[side].last_error = "disk full"
    assert not s.capture_error()
    assert ("Me" if side == "mic" else "Computer") in s.source_warning
    for t in (3., 90.):
        now[0] = t
        devices[other].feed(b'CD' * 1600)
    s.stop()
    assert len([e for e in words(s) if e.speaker == ("Me" if other == "mic" else "Computer")]) == 2
    s.transcript_saved = True
    s.finish_recording()
    assert recording_recovery.find_recordings(Path(s.work_dir).parent.parent)


def test_no_partial_availability(monkeypatch):
    monkeypatch.setattr(recorder, "mic_available", lambda: True)
    monkeypatch.setattr(recorder, "loopback_available", lambda: False)
    assert not live.is_available("dual")
    monkeypatch.setattr(recorder, "loopback_available", lambda: True)
    assert live.is_available("dual")


@pytest.mark.parametrize("mode,ppm", [("mic", 100), ("loopback", -100)])
def test_three_hours_of_clock_drift(tmp_path, mode, ppm):
    from core.live_dual import _Track

    cfg = live.SegmenterConfig()
    rng = random.Random(ppm + 400)
    audio = tmp_path / "session.wav"
    audio.touch()
    track = _Track(str(audio), audio.stat(), mode, cfg)
    rate = 16000
    actual = rate * (1 + ppm / 1e6)
    truth = []
    frames = 0
    try:
        while frames / actual < 10800:
            t = frames / actual
            if mode == "loopback" and 100 < t % 1200 < 850:
                frames += round(750 * actual)
                continue
            n = rng.randint(350, 1700)
            frames += n
            if t % 60 < 2.5:
                if not truth or t - truth[-1] >= 30:
                    truth.append(t)
                block = b'AB' * n
            else:
                block = bytes(n * 2)
            track.feed(block, rate, frames / actual + rng.uniform(0, .025))
        track.flush()
        starts = []
        while (span := track.peek()):
            starts.append(span.start)
            track.next = None
        assert len(starts) == len(truth)
        errors = [abs(s - t) for s, t in zip(starts, truth)]
        print(mode, len(starts), "max error", max(errors), "last", starts[-1])
        assert max(errors) < .3
        assert starts[-1] > 10739
        assert track.frames == track.indexed
    finally:
        track.index.close()


def test_slow_decoder_spills_in_order_and_drains(meeting, monkeypatch, request):
    s, devices, now, calls = meeting
    monkeypatch.setattr("core.live_dual.compare", lambda *a: "")
    decode = s.transcribe_chunk
    available = threading.Semaphore(0)
    progress = threading.Semaphore(0)
    # The producer controls virtual time. A slow disk cannot grant a
    # decode or drop a chunk. Unblock teardown if an assertion aborts it.
    request.addfinalizer(lambda: available.release(60))

    def slow(path):
        available.acquire()
        return decode(path)

    emit = s._emit

    def delivered(event):
        emit(event)
        if event.kind == "text":
            progress.release()

    s._emit = delivered

    s.transcribe_chunk = slow
    s.config = live.SegmenterConfig(max_chunk_s=2.)
    s.start()
    for i in range(600):
        now[0] = (i + 1) / 10
        devices["mic"].feed(b'AB' * 1600)
        devices["loopback"].feed(b'CD' * 1600)
        # One 2s chunk per six virtual seconds, while capture continues.
        if (i + 1) % 60 == 0:
            available.release()
            assert progress.acquire(timeout=5)
    assert {p[:2] for p in calls} == {b'AB', b'CD'}
    s.stop_capture()
    assert s.pending_chunks() in (50, 51)  # event can precede clearing busy
    assert s._chunks.empty() and not s.dropped_chunks
    assert all(t.index.tell() <= 30 * 25 for t in s._tracks)
    assert any(e.kind == "warning" for e in s.drain_events())
    available.release(50)
    assert s.wait_drained(60)  # fifty chunks on the slow disk of a busy CI machine
    assert not s.pending_chunks()
    for token in (b'AB', b'CD'):
        assert sum(p.count(token) for p in calls) == 60 * 16000
    assert len(calls) == 60


@pytest.mark.parametrize("empty", [False, True])
def test_echo_requires_verified_computer_text(meeting, empty):
    import array

    s, devices, now, _ = meeting
    rng = random.Random(5)
    ref = array.array("h", (2 * rng.randint(-12000, 12000) for _ in range(16000)))
    mic = array.array("h", (v // 2 + rng.randint(-10, 10) for v in ref))
    answers = iter(["" if empty else "playback", "answer"])
    s.transcribe_chunk = lambda _: next(answers)
    s.start()
    for i in range(12):
        now[0] = (i + 1) / 10
        if i < 10:
            devices["loopback"].feed(ref[i * 1600:(i + 1) * 1600].tobytes())
        if i >= 2:
            devices["mic"].feed(mic[(i - 2) * 1600:(i - 1) * 1600].tobytes())
    s.stop()
    assert [e.speaker for e in words(s)] == ["Me" if empty else "Computer"]


def test_clock_failure_independent_and_visible(meeting):
    s, devices, now, _ = meeting
    s.start()
    s._tracks[0].index.close()
    for t in [1., 5., 10.]:
        now[0] = t
        for device in devices.values():
            device.feed(b'AB' * 800)
    s.stop()
    assert "Me" in s.source_warning
    assert len([e for e in words(s) if e.speaker == "Computer"]) == 3


def test_clock_collision_isolated(meeting):
    s, devices, now, _ = meeting
    path = Path(s.work_dir) / "live-loopback.clock"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"other data")
    s.start()
    now[0] = 1
    devices["mic"].feed(b"AA" * 1600)
    s.stop()
    assert path.read_bytes() == b"other data"
    assert "Computer" in s.source_warning
    assert [ev.speaker for ev in words(s)] == ["Me"]


def test_stalled_mic_and_muted_mic_are_named(meeting):
    s, devices, now, _ = meeting
    s.start()
    now[0] = 7
    assert "Me" in s.source_warning and "Computer" not in s.source_warning
    for _ in range(60):
        now[0] += .1
        devices["mic"].feed(bytes(3200))
    assert "Me" in s.source_warning and not s.capture_error()
    now[0] += .1
    devices["mic"].feed(b"AB" * 1600)
    assert not s.source_warning


def _meeting_in_a_room(meeting, answer, words_heard):
    """The microphone opens on a click, then hears the speaker's playback."""
    import array

    import numpy as np

    from tests.core.test_live_echo import example, room

    s, devices, now, _ = meeting
    rate = 16000
    mic, ref = example(0.07)
    played = np.concatenate([np.zeros(rate), ref[9600:9600 + len(mic)], np.zeros(rate)])
    heard = np.concatenate([np.zeros(rate), room(mic), np.zeros(rate)])
    heard[1600:rate + 1600] += np.random.default_rng(1).normal(0, 600, rate)
    if answer:
        heard[2 * rate:4 * rate] += 4 * example(0, seed=8)[0][:2 * rate]
    s.transcribe_chunk = lambda _: next(words_heard)
    s.start()
    for i in range(len(heard) // 1600):
        now[0] = (i + 1) / 10
        for mode, x in (("mic", heard), ("loopback", played)):
            block = x[i * 1600:(i + 1) * 1600].clip(-32768, 32767).astype("<i2").tobytes()
            devices[mode].feed(array.array("h", block).tobytes())
    s.stop()
    return words(s)


def test_playback_is_judged_before_an_earlier_microphone_chunk(meeting):
    lines = _meeting_in_a_room(meeting, False, iter(["what the playback says"] + ["What the playback says."] * 5))
    assert {e.speaker for e in lines} == {"Computer"}


def test_answer_over_playback_is_kept_in_time_order(meeting):
    lines = _meeting_in_a_room(meeting, True, iter(["the playback"] + ["I do not agree"] * 5))
    assert {e.speaker for e in lines} == {"Computer", "Me"}
    assert [e.start for e in lines] == sorted(e.start for e in lines)


@pytest.mark.parametrize("answer_at", [0.3, 2.2])
def test_short_answer_beside_a_long_echo_is_kept(meeting, answer_at):
    """"No." in one microphone chunk with nine echoed words is one word in ten."""
    import numpy as np

    from tests.core.test_live_echo import example, room

    s, devices, now, _ = meeting
    rate = 16000
    mic, ref = example(0.07, noise=60)
    played = np.concatenate([np.zeros(rate), ref[9600:9600 + len(mic)], np.zeros(rate)])
    heard = np.concatenate([np.zeros(rate), room(mic), np.zeros(rate)])
    begin, size = round(answer_at * rate), rate * 35 // 100
    heard[begin:begin + size] += 1.5 * example(0, seed=8)[0][:size]
    sentence = "We should send the final report to Alice today."
    s.config = live.SegmenterConfig(min_chunk_s=4.)
    answers = iter([sentence, "No. " + sentence])
    s.transcribe_chunk = lambda _: next(answers, "")
    s.start()
    for i in range(len(heard) // 1600):
        now[0] = (i + 1) / 10
        for mode, x in (("mic", heard), ("loopback", played)):
            devices[mode].feed(x[i * 1600:(i + 1) * 1600].clip(-32768, 32767).astype("<i2").tobytes())
    s.stop()
    assert any(e.speaker == "Me" and e.raw_text.startswith("No.") for e in words(s))
    assert "Me: No. We should" in Path(s.journal_path).read_text(encoding="utf-8")


def _overlap(s, devices, now):
    """Microphone 0-3 s, playback 1-3.5 s, then silence."""
    for i in range(45):
        now[0] = (i + 1) / 10
        devices["mic"].feed((6000 if i < 30 else 0).to_bytes(2, "little") * 1600)
        devices["loopback"].feed((5000 if 10 <= i < 35 else 0).to_bytes(2, "little") * 1600)


def test_waiting_playback_line_is_already_in_the_journal(meeting):
    s, devices, now, _ = meeting
    entered, gate = threading.Event(), threading.Event()
    answers = iter(["computer said this", "me"])

    def decode(_):
        text = next(answers)
        if text == "me":
            entered.set()
            assert gate.wait(10)
        return text

    s.transcribe_chunk = decode
    s.start()
    _overlap(s, devices, now)
    try:
        assert entered.wait(10)
        assert s._later and s.unsaved_text
        assert "Computer: computer said this" in Path(s.journal_path).read_text(encoding="utf-8")
    finally:
        gate.set()
    s.stop()
    assert [e.speaker for e in words(s)] == ["Me", "Computer"]
    assert Path(s.journal_path).read_text(encoding="utf-8").count("computer said this") == 1


def test_unreadable_microphone_chunk_releases_waiting_lines(meeting, monkeypatch):
    from core import live_dual

    s, devices, now, _ = meeting
    read = live_dual._Track.audio

    def audio(self, span, rate):
        if self.mode == "mic":
            raise OSError("sharing violation")
        return read(self, span, rate)

    monkeypatch.setattr(live_dual._Track, "audio", audio)
    s.start()
    _overlap(s, devices, now)
    deadline = threading.Event()
    for _ in range(100):  # Capture goes on: the line must not wait for Stop.
        if s._tracks[0].problem and not s._later and s._text_events:
            break
        deadline.wait(.1)
    assert [e.speaker for e in words(s)] == ["Computer"]


def test_quiet_start_of_a_word_reaches_the_decoder(meeting):
    s, devices, now, calls = meeting
    s.start()
    for i in range(50):
        now[0] = (i + 1) / 10
        level = 0 if i < 25 else 380 if i < 29 else 6000 if i < 45 else 0
        devices["mic"].feed(level.to_bytes(2, "little") * 1600)
    s.stop()
    assert sum(c.count((380).to_bytes(2, "little")) for c in calls) >= 4700
    assert words(s)[0].start == pytest.approx(2.6, abs=.02)


@pytest.mark.parametrize("leaf", ["live-mic.clock", "live-loopback.clock",
                                  "live-session.wav", "live-computer.wav"])
def test_empty_cleanup_rechecks_after_marker_retirement(meeting, monkeypatch, leaf):
    session, *_ = meeting
    session.start()
    session.stop()
    path = Path(session.work_dir) / leaf
    finish = session._lease.finish

    def swap():
        finish()
        path.rename(path.with_suffix(".original"))
        path.write_bytes(b"other")

    monkeypatch.setattr(session._lease, "finish", swap)
    session.finish_recording()
    assert path.read_bytes() == b"other"


@pytest.mark.parametrize("valid", [False, True])
def test_empty_wav_is_a_header_not_just_a_size(meeting, valid):
    session, devices, *_ = meeting
    session.start()
    path = Path(session.recording_path)
    if valid:
        recorder._CaptureWave(str(path), 16000, devices["mic"].reserved_output).close()
    else:
        path.write_bytes(b"x" * 44)
    session.stop()
    session.finish_recording()
    if valid:
        assert not path.exists()
    else:
        assert path.read_bytes() == b"x" * 44


def test_failed_start_leaves_nothing_behind(tmp_path, monkeypatch):
    class Broken(Device):
        def start(self):
            raise OSError("no device")

    monkeypatch.setattr(recorder, "Recorder", lambda **kw: Broken(**kw))
    s = DualSession(lambda _: "", str(tmp_path / "live" / "m"))
    with pytest.raises(recorder.RecorderUnavailable):
        s.start()
    s.finish_recording()
    assert not Path(s.work_dir).exists()


def test_staggered_callbacks_echo(meeting):
    import array
    s, devices, now, _ = meeting
    s.start()
    rng = random.Random(73)
    signal = [rng.randint(-12000, 12000) for _ in range(16000)]
    mic = array.array("h", [0] * 800 + [v // 2 for v in signal]).tobytes()
    ref = array.array("h", [0] * 1440 + [v for v in signal for _ in range(3)]).tobytes()
    packets = []
    for mode, rate, data in [("mic", 16000, mic), ("loopback", 48000, ref)]:
        for i in range(0, len(data), 2048):
            end = min(i + 2048, len(data))
            packets.append((end / (rate * 2), mode, rate, data[i:end]))
    for when, mode, rate, block in sorted(packets):
        now[0] = when
        devices[mode].feed(block, rate)
    s.stop()
    assert [ev.speaker for ev in words(s)] == ["Computer"]


def test_stop_signals_both_before_join(meeting, monkeypatch):
    s, devices, now, _ = meeting
    s.start()
    peer = devices["loopback"]
    seen = []
    monkeypatch.setattr(devices["mic"], "stop", lambda: seen.append(peer.startup_cancel.is_set()))
    s.stop_capture()
    devices["mic"].running = False
    assert seen == [True]


def test_async_permission_denial_preserves_peer_marker(meeting):
    s, devices, now, _ = meeting
    s.start()
    mic = devices["mic"]
    mic.mic_opened_at = None
    mic.running = False
    mic.last_error = "access denied"
    now[0] = .1
    devices["loopback"].feed(bytes(3200))
    s.stop()
    s.finish_recording()
    found = recording_recovery.find_recordings(Path(s.work_dir).parent.parent)
    assert [entry.source for entry in found] == ["loopback"]


def test_invalid_clock_record_rejected(tmp_path):
    from core.live_dual import _Track, _RECORD

    path = tmp_path / "fake.wav"
    path.touch()
    track = _Track(str(path), path.stat(), "mic", live.SegmenterConfig())
    try:
        track.rate = 16000
        track.frames = 48000
        for start, frames, rate in [(float("nan"), 10, 16000), (0, 0xffffffff, 16000),
                                    (0, 10, 0), (0, 48001, 16000)]:
            track.index.seek(0)
            track.index.write(_RECORD.pack(start, 0, frames, rate, True))
            track.written = 1
            with pytest.raises(ValueError):
                track.peek()
    finally:
        track.index.close()


def test_echo_with_quiet_intro_and_boundary_pause(meeting):
    """Playback can cross the minimum chunk length before its faint echo does."""
    import array
    rng = random.Random(19)
    s, devices, now, _ = meeting
    s.start()
    for i in range(50):
        level = 960 if i < 4 else (0 if i in range(15, 21) or i >= 39 else 9000)
        ref = [rng.randint(-level, level) for _ in range(1600)]
        now[0] = (i + 1) / 10
        devices["loopback"].feed(array.array("h", ref).tobytes())
        if i:
            devices["mic"].feed(mic)
        mic = array.array("h", (v // 3 for v in ref)).tobytes()
    s.stop()
    assert [e.speaker for e in words(s)] == ["Computer"]


def test_dual_extra_writer_formats(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import zipfile

    from app.widgets import live_tab

    raw = "hello <world>"
    segments = [dict(text=raw, start=0., end=2., speaker=s) for s in ("Me", "Computer")]
    app = SimpleNamespace(live_lines=["Me: " + raw, "Computer: " + raw], _live_segments=segments,
                          live_session=None, _live_held=[], log=lambda value: None)
    monkeypatch.setattr(live_tab, "show_error", lambda *a, **kw: pytest.fail(str(kw)))
    for suffix in ("express_scribe.txt", "docx", "pdf", "html"):
        path = tmp_path / ("session." + suffix)
        monkeypatch.setattr(live_tab.filedialog, "asksaveasfilename", lambda **kw: str(path))
        assert live_tab._save(app)
        if suffix == "pdf":
            assert path.read_bytes().startswith(b"%PDF")
        elif suffix == "docx":
            with zipfile.ZipFile(path) as doc:
                xml = doc.read("word/document.xml")
            assert b"Computer:" in xml and b"Me:" in xml
        elif suffix == "html":
            markup = path.read_text(encoding="utf-8")
            assert '<bdi class="spk">Me</bdi>' in markup
            assert '<bdi class="spk">Computer</bdi>' in markup
            assert "&lt;world&gt;" in markup
        else:
            assert "[00:00:00] Me:" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("delay", [0, .5, 1., 1.5])
def test_initial_burst(tmp_path, delay):
    from core import live_dual, live_mix

    path = tmp_path / "speech.wav"
    packets = [bytes(2048) if i % 50 < 24 else b"AB" * 1024 for i in range(300)]
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        wav.writeframes(b"".join(packets))
    track = live_dual._Track(str(path), path.stat(), "mic", live.SegmenterConfig())
    with track.index:
        for i, packet in enumerate(packets):
            track.feed(packet, 16000, max((i + 1) * .064, delay + i * .001))
        track.flush()
    with path.open("rb") as audio:
        spans = live_mix._clock(audio, tmp_path / "live-mic.clock")
    assert spans[0].start == pytest.approx(0., abs=.01)


def test_dual_requests_both_stops_before_cancel(meeting):
    session, devices, *_ = meeting
    session.start()
    seen = []
    for device in devices.values():
        device.request_stop = lambda: seen.append(session.startup_cancel.is_set())
    session.stop_capture()
    assert seen == [False, False]


def test_computer_silence_hint_clears_on_sound(meeting):
    from types import SimpleNamespace
    from app.widgets import live_tab

    s, devices, now, _ = meeting
    s.start()
    shown = []
    app = SimpleNamespace(live_session=s, live_status_var=SimpleNamespace(set=shown.append))
    for now[0] in (6., 9.):
        devices["mic"].feed(b"AB" * 1024)
        devices["loopback"].feed(bytes(2048))
        live_tab._check_health(app)
    assert shown == ["Computer: No speech detected"]
    assert not s.source_warning
    devices["loopback"].feed(b"AB" * 1024)
    live_tab._check_health(app)
    assert shown[-1] == "Listening…"
    s.stop()
    assert not s.incomplete_reason
