"""The accurate pass follows the native clocks, never the GUI transcript offset."""
import os
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from core import live_mix, live_sidecar
from core.live_dual import _RECORD


def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    folder = tmp_path / "نام‌کلاس" / "live-recording-20261226-113200"
    folder.mkdir(parents=True)
    paths, clocks = [], []
    for source, rate, starts in [("mic", 44100, [0., 1.]), ("loopback", 48000, [.7, 6.7])]:
        paths.append(str(folder / f"live-{source} (1).wav"))
        clock = folder / f"live-{source} (1).clock"
        clocks.append(str(clock))
        with wave.open(paths[-1], "wb") as audio, clock.open("wb") as index:
            audio.setparams((1, 2, rate, 0, "NONE", ""))
            for i, start in enumerate(starts):
                pcm = np.zeros(rate, dtype="<i2")
                pcm[rate//10:rate//5] = 13000
                audio.writeframes(pcm.tobytes())
                index.write(_RECORD.pack(start, i * rate, rate, rate, True))
    return paths, clocks


@pytest.mark.parametrize("kind", ["marks", "labels"])
@pytest.mark.parametrize("foreign", [True, False])
def test_live_metadata_never_clobbers_an_arrival(tmp_path, monkeypatch, kind, foreign, caplog):
    from core import convert

    paths, _ = pair(tmp_path, monkeypatch)
    info = Path(paths[0]).stat()
    args = ((info.st_ino, info.st_size, info.st_mtime_ns), "attempt", paths[0])
    target = (live_sidecar._mark_path(*args) if kind == "marks"
              else live_sidecar._path(live_sidecar._key(info)))
    stage = convert._stage_output_chunks
    original = '{"name":"صدای‌من العربية 中文 ไทย Việt English"}'.encode()

    def racing_stage(*a, **kw):
        staged = stage(*a, **kw)
        if foreign:
            target.write_bytes(original)
        return staged

    monkeypatch.setattr(convert, "_stage_output_chunks", racing_stage)
    if kind == "marks":
        live_sidecar.save_marks(*args, [.7])
    else:
        live_sidecar.save(info, ("Me", "Computer"), [[], []])
    assert list(target.parent.iterdir()) == [target]
    if foreign:
        assert target.read_bytes() == original and caplog.records
    elif kind == "marks":
        assert live_sidecar.load_marks(*args) == [.7]
    else:
        assert live_sidecar.load(info) is not None


def test_changed_live_staging_is_neither_published_nor_removed(tmp_path, monkeypatch):
    from core import convert
    paths, _ = pair(tmp_path, monkeypatch)
    args = ((1, 2, 3), "attempt", paths[0])
    stage = convert._stage_output_chunks
    changed = []

    def swap(*a, **kw):
        staged = Path(stage(*a, **kw))
        staged.write_bytes(b"[1.7]")
        changed.append(staged)
        return str(staged)

    monkeypatch.setattr(convert, "_stage_output_chunks", swap)
    live_sidecar.save_marks(*args, [.7])
    assert not live_sidecar._mark_path(*args).exists()
    assert changed[0].read_bytes() == b"[1.7]"


def test_offset_gap_and_no_overwrite(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    before = [Path(p).read_bytes() for p in paths + clocks]
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    [second] = live_mix.prepare(paths, clocks=clocks)
    assert second != mixed
    assert Path(mixed).parent == Path(paths[0]).parent.parent
    assert before == [Path(p).read_bytes() for p in paths + clocks]
    with wave.open(mixed, "rb") as audio:
        assert audio.getframerate() == 16000
        assert audio.getnframes() == 123200
        data = np.frombuffer(audio.readframes(123200), dtype="<i2")
    assert not data[32000:107200].any()
    for start in [.1, .8, 1.1, 6.8]:
        assert data[round((start + .05) * 16000)] == 13000


@pytest.mark.parametrize("locked", [0, 1, None])
def test_unknown_peer_cannot_cast_a_single_vote(tmp_path, monkeypatch, locked):
    paths, clocks = pair(tmp_path, monkeypatch)
    Path(clocks[1]).write_bytes(_RECORD.pack(0., 0, 48000, 48000, True)
                                + _RECORD.pack(6.7, 48000, 48000, 48000, True))
    if locked is not None:
        original = Path.open

        def sharing_violation(path, *args, **kwargs):
            if path == Path(clocks[locked]):
                raise PermissionError("sharing violation")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", sharing_violation)
    times, missing = live_mix.separate_marks(paths, clocks, {}, [.15, 6.85])
    assert .15 in missing
    if locked is None:
        assert times[1] == pytest.approx([1.15])
    else:
        assert missing == [.15, 6.85] and times == [[], []]


@pytest.mark.parametrize("damage", ["partial", "missing-tail", "nan", "length", "repeated-time"])
def test_invalid_pair_falls_back(tmp_path, monkeypatch, damage):
    paths, clocks = pair(tmp_path, monkeypatch)
    clock = Path(clocks[0])
    if damage == "length":
        stage = live_mix._stage_output_chunks

        def truncate(*args):
            name = stage(*args)
            with open(name, "r+b") as f:
                f.truncate(44)
            return name

        monkeypatch.setattr(live_mix, "_stage_output_chunks", truncate)
    elif damage == "nan":
        clock.write_bytes(_RECORD.pack(float("nan"), 0, 88200, 44100, True))
    elif damage == "repeated-time":
        clock.write_bytes(clock.read_bytes()[:_RECORD.size] + _RECORD.pack(0., 44100, 44100, 44100, True))
    else:
        clock.write_bytes(clock.read_bytes()[:-1 if damage == "partial" else -_RECORD.size])
    assert live_mix.prepare(paths, clocks=clocks) == paths
    assert all(Path(p).exists() for p in paths)
    assert not list(clock.parent.parent.glob("*.wav"))
    assert not list(clock.parent.parent.glob("*.part"))


def test_no_ducking_and_soft_limit_across_windows(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    for index, (p, c) in enumerate(zip(paths, clocks)):
        pcm = np.full(12 * 16000, (10000, 15000)[index], dtype="<i2")
        pcm[10 * 16000:11 * 16000] = -30000
        with wave.open(p, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(pcm.tobytes())
        Path(c).write_bytes(_RECORD.pack(0., 0, len(pcm), 16000, True))
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed, "rb") as audio:
        data = np.frombuffer(audio.readframes(192000), dtype="<i2")
    assert np.all(data[:160000] == 25000) and np.all(data[176000:] == 25000)
    assert np.all(data[160000:176000] < -30000)
    rows = [{"text": "مرحبا", "start": 1., "end": 2.}]
    assert live_sidecar.apply(os.stat(mixed), rows) is None
    assert "speaker" not in rows[0]


def test_clock_slew_does_not_trigger_fallback(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    clock = Path(clocks[0])
    clock.write_bytes(clock.read_bytes()[:_RECORD.size] + _RECORD.pack(.75, 44100, 44100, 44100, True))
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    assert mixed not in paths


def test_source_labels_before_corrections(tmp_path, monkeypatch):
    from core import transcriber

    paths, clocks = pair(tmp_path, monkeypatch)
    [mixed] = live_mix.prepare(paths, ("من", "电脑"), clocks=clocks)
    assert not list(Path(mixed).parent.glob("*.json"))
    task = SimpleNamespace(file_path=mixed, cancelled=False, _check_post_audio=lambda: None,
                           checkpoint_source_stat=os.stat(mixed), clip_start=None, clip_end=None)
    info = task.checkpoint_source_stat
    task.live_labels = {live_sidecar._key(info): live_sidecar.load(info)}
    monkeypatch.setattr(transcriber, "config", {"auto_chapters_enabled": False,
                                              "hallucination_detect_enabled": False})
    seen = []

    def corrections(rows, log_cb):
        seen.extend(row.get("speaker") for row in rows)
        return rows

    monkeypatch.setattr(transcriber, "_apply_corrections", corrections)
    rows = [{"text": "می‌روم", "start": .1, "end": .2},
            {"text": "ไทย", "start": 3., "end": 4.},
            {"text": "Việt", "start": 6.9, "end": 7.},
            {"text": "Tiếng", "start": 6.8, "end": 6.9}]
    assert transcriber._run_post_pipeline(task, rows, "fa", None) == 2
    assert seen == ["من", None, None, "电脑"]
    assert task.has_speaker_labels and not task.speaker_labels_failed
    for row in rows:
        row.pop("speaker", None)
    task.clip_start = 1.
    assert transcriber._run_post_pipeline(task, rows, "fa", None) == 0
    task.clip_start = None
    monkeypatch.setattr(live_sidecar, "apply", lambda *args: 1 / 0)
    assert transcriber._run_post_pipeline(task, rows, "fa", None) == 0
    assert not task.speaker_labels_failed


def test_labels_identity_and_rejection(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    [metadata] = list((tmp_path / "profile").rglob("*.json"))
    renamed = Path(mixed).rename(tmp_path / "اجتماع.wav")
    rows = [{"text": "a", "start": .1, "end": .2, "speaker": "Speaker 1"},
            {"text": "b", "start": 7., "end": 7.3, "speaker": "Speaker 2"}]
    assert live_sidecar.apply(renamed.stat(), rows) == 2
    assert [s["speaker"] for s in rows] == ["Me", "Speaker 2"]
    identity = renamed.stat()
    os.utime(renamed, (12345, 12345))
    assert live_sidecar.apply(renamed.stat(), rows) is None
    metadata.write_bytes(b"{")
    assert live_sidecar.apply(identity, rows) is None


def test_failed_label_disk_does_not_discard_mix(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    monkeypatch.setattr(live_sidecar, "save", lambda *args: 1 / 0)
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    assert Path(mixed).stat().st_size == 44 + 2 * 123200


def test_slow_label_disk_never_delays_job(tmp_path, monkeypatch):
    import threading
    import time
    from core import transcriber

    paths, _ = pair(tmp_path, monkeypatch)
    task = SimpleNamespace(file_path=paths[0], cancelled=False, _check_post_audio=lambda: None,
                           clip_start=None, clip_end=None)
    started, release = threading.Event(), threading.Event()

    def slow(key):
        started.set()
        release.wait(5)
        raise FileNotFoundError()

    monkeypatch.setattr(live_sidecar, "_path", slow)
    monkeypatch.setattr(transcriber, "config", {"auto_chapters_enabled": False,
                                              "hallucination_detect_enabled": False})
    try:
        transcriber._note_run_identity(task)
        assert started.wait(2)
        rows = [{"text": "你好", "start": .1, "end": .2}]
        before = time.monotonic()
        assert transcriber._run_post_pipeline(task, rows, "zh", None) == 0
        assert time.monotonic() - before < 2
        assert "speaker" not in rows[0]
    finally:
        release.set()


def test_three_hours_streamed_in_bounded_memory():
    import tracemalloc
    from core.live_dual import _Span

    class Source:
        def read(self, count):
            return b"\x10\x01" * (count // 2)

    duration = 10800
    tracemalloc.start()
    try:
        spans = [_Span(i, i * 16000, 12 * 16000, 16000, True) for i in range(0, duration, 12)]
        tracks = [(Source(), spans), (Source(), spans)]
        size = sum(map(len, live_mix._blocks(tracks, duration * 16000)))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert size == 44 + duration * 32000
    assert peak < 200_000_000


def test_local_overlap_with_compensating_gap(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    with wave.open(paths[0], "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(b"ab" * 64000)
    Path(clocks[0]).write_bytes(b"".join(
        _RECORD.pack(t, i * 16000, 16000, 16000, True) for i, t in enumerate([0., 0., 2., 3.])))
    assert live_mix.prepare(paths, clocks=clocks) == paths


def test_silent_padding_cannot_vote(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    rows = [dict(text="مرحبا", start=.5, end=1.), dict(text="ไทย", start=.3, end=.6),
            dict(text="Hi", start=.1, end=.89)]
    live_sidecar.apply(os.stat(mixed), rows)
    assert [r.get("speaker") for r in rows] == ["Computer", None, None]


@pytest.mark.parametrize("bridge", ["padding", "words", "voice", "unrelated"])
def test_live_line_stops_before_long_pause(tmp_path, monkeypatch, bridge):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    path = tmp_path / "لقاء.wav"
    path.write_bytes(bytes(44 + 32000 * 65))
    mic = [(23., 24.)] if bridge == "voice" else []
    live_sidecar.save(path.stat(), ("Me", "Computer"), [mic, [(1., 4.), (61., 64.)]])
    rows = [dict(start=.7, end=61.2, text="می‌روم"),
            dict(start=62. if bridge == "unrelated" else 61.2, end=64., text="ไทย")]
    if bridge == "words":
        rows[0]["words"] = [dict(start=1., end=61.2)]
    live_sidecar.apply(path.stat(), rows)
    assert rows[0]["end"] == (4.4 if bridge == "padding" else 61.2)
    assert rows[1]["end"] == 64.


def test_stationary_noise_does_not_vote_over_a_voice():
    signal = np.random.default_rng(34).integers(-1500, 1500, 48000, dtype="<i2")
    signal[24000:33600] = 8000
    turns = []
    live_mix._voiced(signal.tobytes(), 48000, 0., .002, turns, 1.)
    assert turns == [(.5, .7)]
    turns.clear()
    ramp = np.random.default_rng(72).uniform(-1, 1, 48000) * np.linspace(500, 8000, 48000)
    live_mix._voiced(ramp.astype("<i2").tobytes(), 48000, 0., .002, turns, 1.)
    assert not turns
    live_mix._voiced(bytes(96000), 48000, 0., .002, turns, 1.)
    assert not turns


@pytest.mark.parametrize("mode", ["mic", "loopback"])
@pytest.mark.parametrize("delay", [0., .2, .65])
def test_buffered_microphone_is_contiguous(tmp_path, monkeypatch, delay, mode):
    from core.live import SegmenterConfig
    from core.live_dual import _Track

    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path / "profile"))
    folder = tmp_path / "گفت‌وگو"
    folder.mkdir()
    mic, other = folder / "mic.wav", folder / "other.wav"
    pcm = np.where(np.arange(256000) < 205824, 9000, -9000).astype("<i2").tobytes()
    for path, data in [(mic, pcm), (other, bytes(32000))]:
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", ""))
            wav.writeframes(data)
    track = _Track(str(mic), mic.stat(), mode, SegmenterConfig())
    with track.index:
        for i in range(250):
            now = (i + 1) * .064
            if i >= 16:
                now = max(now, 17 * .064 + delay + .001 * (i - 16))
            track.feed(pcm[i * 2048:(i + 1) * 2048], 16000, now)
        track.flush()
    other_clock = folder / "other.clock"
    other_clock.write_bytes(_RECORD.pack(0., 0, 16000, 16000, False))
    [mixed] = live_mix.prepare([str(mic), str(other)], clocks=[str(track.index.name), str(other_clock)])
    with wave.open(mixed, "rb") as wav:
        assert wav.readframes(300000) == pcm


@pytest.mark.parametrize("mode", ["mic", "loopback"])
@pytest.mark.parametrize("second_delay", [.04, .26, .31, None])
def test_staggered_backlog_or_real_pause(tmp_path, mode, second_delay):
    from core.live import SegmenterConfig
    from core.live_dual import _Track

    path = tmp_path / "صدای‌من.wav"
    path.touch()
    track = _Track(str(path), path.stat(), mode, SegmenterConfig())
    packet = b"\x00\x20" * 320
    with track.index:
        for i in range(250):
            now = (i + 1) * .02
            if i >= 50:
                # A second scheduling delay interrupts the burst. One
                # normally spaced read is not evidence the FIFO is empty.
                if second_delay is not None:
                    after = 53 if second_delay == .31 else 50
                    now = max(now, 1.33 + .001 * (i - 50) + (second_delay if i > after else 0.))
                else:
                    now += .31
            track.feed(packet, 16000, now)
        track.flush()
        track.index.seek(0)
        spans = list(_RECORD.iter_unpack(track.index.read()))
    assert sum(row[2] for row in spans) == 80000
    assert spans[-1][0] + spans[-1][2] / 16000 == pytest.approx(5. if second_delay is not None else 5.31, abs=.005)


@pytest.mark.parametrize("mode", ["mic", "loopback"])
@pytest.mark.parametrize("gap", [0., .31])
@pytest.mark.parametrize("tail", [15, 85])
def test_new_stall_after_catchup_cannot_redate_older_packets(tmp_path, mode, gap, tail):
    from core.live import SegmenterConfig
    from core.live_dual import _Track

    path = tmp_path / "録音.wav"
    path.touch()
    track = _Track(str(path), path.stat(), mode, SegmenterConfig())
    packet = b"\x00\x20" * 320
    with track.index:
        for i in range(50):
            track.feed(packet, 16000, (i + 1) * .02)
        # Five caught-up bursts, then a stall of 300 ms or 1.7 s.
        for burst in range(1, 6):
            for _ in range(12):
                track.feed(packet, 16000, 1. + burst * .24)
        end = 2.2 + tail * .02 + gap
        for _ in range(tail):
            track.feed(packet, 16000, end)
        track.flush()
        track.index.seek(0)
        spans = list(_RECORD.iter_unpack(track.index.read()))
    assert sum(n for _, _, n, _, _ in spans) == 35200 + tail * 320
    for start, first, *_ in spans:
        assert start == pytest.approx(first / 16000 + (gap if first >= 35200 else 0.), abs=.005)
    assert track.end == pytest.approx(end, abs=.005)


def test_slew_never_sums_one_source_twice(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    with wave.open(paths[0], "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(np.repeat(np.array([8000, -8000], dtype="<i2"), 16000).tobytes())
    Path(clocks[0]).write_bytes(_RECORD.pack(0., 0, 16000, 16000, True)
                                + _RECORD.pack(.995, 16000, 16000, 16000, True))
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed, "rb") as wav:
        values = np.frombuffer(wav.readframes(32000), dtype="<i2")
    assert np.all(np.abs(values[15800:16100]) == 8000)


@pytest.mark.parametrize("boundary", [.75, 1.])
def test_votes_follow_resized_audio(tmp_path, monkeypatch, boundary):
    paths, clocks = pair(tmp_path, monkeypatch)
    pcm = np.zeros(32000, dtype="<i2")
    pcm[12800:16000] = 9000
    with wave.open(paths[0], "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pcm.tobytes())
    Path(clocks[0]).write_bytes(_RECORD.pack(0., 0, 16000, 16000, True)
                                + _RECORD.pack(boundary, 16000, 16000, 16000, False))
    [mixed] = live_mix.prepare(paths, clocks=clocks)
    rows = [dict(text="سلام", start=.81 * boundary, end=.98 * boundary)]
    live_sidecar.apply(os.stat(mixed), rows)
    assert rows[0].get("speaker") == "Me"


@pytest.mark.parametrize("peer,expected", [(-10000, 20000), (-9200, 19200), (-5000, 5000), (10000, 20000)])
def test_mix_uses_one_polarity_for_entire_take(tmp_path, monkeypatch, peer, expected):
    paths, clocks = pair(tmp_path, monkeypatch)
    for path, clock, level in zip(paths, clocks, (10000, peer)):
        # A short in-phase opening before the sustained signal crosses a window.
        pcm = np.full(11 * 16000, level, dtype="<i2")
        pcm[:160] = 10000
        pcm[1::2] *= -1
        with wave.open(path, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(pcm.tobytes())
        Path(clock).write_bytes(_RECORD.pack(0., 0, len(pcm), 16000, True))
    originals = [Path(p).read_bytes() for p in paths]
    mixed, = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed) as audio:
        result = np.frombuffer(audio.readframes(176000), "<i2")
    assert result[160] == result[-2] == expected
    assert result[0] == (0 if peer < -5000 else 20000)
    assert [Path(p).read_bytes() for p in paths] == originals


@pytest.mark.parametrize("duration,expected", [(4000, 20000), (1600, 0), (160000, 0)])
def test_mix_counts_sustained_overlap_only(tmp_path, monkeypatch, duration, expected):
    paths, clocks = pair(tmp_path, monkeypatch)
    for i, (path, clock) in enumerate(zip(paths, clocks)):
        pcm = np.tile(np.array([10000, 0, -10000, 0], dtype="<i2"), (16000 + duration) // 4)
        if duration == 160000:
            pcm[16000:] = 0
            pcm[16000::16000] = 10000
        if i:
            pcm[:16000] = 1
            pcm[16000:] *= -1
        with wave.open(path, "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", ""))
            audio.writeframes(pcm.tobytes())
        Path(clock).write_bytes(_RECORD.pack(0., 0, len(pcm), 16000, True))
    mixed, = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed) as audio:
        result = np.frombuffer(audio.readframes(len(pcm)), "<i2")
    assert result[0] == (9999 if expected else 10001) and result[16000] == expected


@pytest.mark.parametrize("start", [2., 2.00002])
def test_single_native_frame_after_pause_keeps_both_tracks(tmp_path, monkeypatch, start):
    paths, clocks = pair(tmp_path, monkeypatch)
    with wave.open(paths[1], "wb") as audio:
        audio.setparams((1, 2, 48000, 0, "NONE", ""))
        audio.writeframes(np.full(48001, 2000, dtype="<i2").tobytes())
    Path(clocks[1]).write_bytes(_RECORD.pack(0., 0, 48000, 48000, True)
                                + _RECORD.pack(start, 48000, 1, 48000, False))
    mixed, = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed) as audio:
        assert audio.getnframes() == round((start + 1 / 48000) * 16000)
        samples = np.frombuffer(audio.readframes(audio.getnframes()), "<i2")
    assert samples[2400] == 15000 and samples[18400] == 13000
    if len(samples) > 32000:
        assert samples[-1] == 2000


def test_single_frame_does_not_fill_a_gap(tmp_path, monkeypatch):
    paths, clocks = pair(tmp_path, monkeypatch)
    with wave.open(paths[1], "wb") as audio:
        audio.setparams((1, 2, 48000, 0, "NONE", ""))
        audio.writeframes(b"\xff\x7f" + bytes(96000))
    Path(clocks[1]).write_bytes(_RECORD.pack(0., 0, 1, 48000, False)
                                + _RECORD.pack(.025, 1, 48000, 48000, False))
    mixed, = live_mix.prepare(paths, clocks=clocks)
    with wave.open(mixed) as audio:
        assert not any(audio.readframes(401))
