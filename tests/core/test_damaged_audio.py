"""The decoder reads to the real end of a damaged file and keeps the times of the media."""
from __future__ import annotations

from contextlib import ExitStack
from fractions import Fraction
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
av = pytest.importorskip("av")
pytest.importorskip("faster_whisper")

from core import media_audio, speech_collect, transcriber  # noqa: E402
from core.task import TranscriptionTask  # noqa: E402
from tests.core.test_delayed_audio_timeline import needs_ffmpeg  # noqa: E402

CODECS = {".webm": "libopus", ".ogg": "libopus", ".flac": "flac", ".mp3": "mp3", ".m4a": "aac", ".aac": "aac", ".mp2": "mp2", ".ac3": "ac3", ".mkv": "aac", ".ts": "aac"}


def encode(path: Path, seconds: float, tones, *, rate=48000, gap=(0.0, 0.0), options=None) -> str:
    """Faint noise with one-second tones; from ``gap[0]`` on, the clock is ``gap[1]`` seconds ahead."""
    time = np.arange(int(seconds * rate)) / rate
    sound = np.random.default_rng(2).uniform(-0.03, 0.03, len(time)).astype(np.float32)
    for tone in tones:
        part = (time >= tone) & (time < tone + 1)
        sound[part] = 0.5 * np.sin(2 * np.pi * 440 * time[part])
    with av.open(str(path), "w", options=options or {}) as out:
        stream = out.add_stream(CODECS[path.suffix], rate=rate, layout="mono")
        size = stream.codec_context.frame_size or 1024
        resampler = av.AudioResampler(format=stream.format.name, layout="mono", rate=rate, frame_size=size)
        done = 0
        for at in range(0, len(sound), size):
            frame = av.AudioFrame.from_ndarray(sound[None, at:at + size], format="fltp", layout="mono")
            frame.sample_rate = rate
            for ready in resampler.resample(frame):
                ready.time_base = Fraction(1, rate)
                ready.pts = done + (round(gap[1] * rate) if done / rate >= gap[0] else 0)
                done += ready.samples
                out.mux(stream.encode(ready))
        out.mux(stream.encode(None))
    return str(path)


def damage(path: str, size: int, at: float = 0.5) -> str:
    data = bytearray(Path(path).read_bytes())
    where = int(len(data) * at)
    data[where:where + size] = np.random.default_rng(1).bytes(size)
    Path(path).write_bytes(data)
    return path


def tones(audio) -> list[float]:
    """The second at which each tone begins; the click at a damaged place is not one."""
    loud = np.abs(audio[:len(audio) // 160 * 160].reshape(-1, 160)).max(axis=1) > 0.1
    begins = [i for i in np.flatnonzero(loud) if loud[i:i + 50].sum() > 45]
    return [round(i / 100, 2) for k, i in enumerate(begins) if k == 0 or i - begins[k - 1] > 50]


@pytest.mark.parametrize("suffix", [".mp3", ".m4a", ".aac", ".mp2", ".ac3"])
@pytest.mark.parametrize("size", [64, 3000, 30000])
def test_a_damaged_place_does_not_end_the_audio(tmp_path, suffix, size):
    path = damage(encode(tmp_path / f"a{suffix}", 20, [2, 17]), size)
    audio = speech_collect.decode_audio(path)
    # Without timestamps the lost time is worked out from the lost bytes; FFmpeg's reader
    # of raw AAC hides most of those.
    lost = 0.1 if suffix == ".m4a" else 0.2
    if suffix == ".aac" and size > 64:
        lost = 0.5 if size == 3000 else 2.5
    assert tones(audio) == pytest.approx([2, 17], abs=lost)
    assert len(audio) / 16000 == pytest.approx(20, abs=lost)


def test_the_skipped_packets_are_counted(tmp_path):
    path = encode(tmp_path / "a.m4a", 20, [2])
    speech_collect.decode_audio(path)
    assert speech_collect.decoding_of(path).damaged == 0
    speech_collect.decode_audio(damage(path, 3000))
    found = speech_collect.decoding_of(path)
    assert found.damaged and found.seconds == pytest.approx(20, abs=0.1)


@pytest.mark.parametrize("rate", [48000, 32000])
def test_two_files_joined_into_one(tmp_path, rate):
    first = Path(encode(tmp_path / "a.mp3", 5, [1])).read_bytes()
    second = Path(encode(tmp_path / "b.mp3", 5, [2], rate=rate)).read_bytes()
    joined = tmp_path / "joined.mp3"
    joined.write_bytes(first[:-100] + second)
    assert tones(speech_collect.decode_audio(str(joined))) == pytest.approx([1, 7], abs=0.15)


def test_a_picture_in_the_tag_of_the_second_file_is_not_time(tmp_path):
    path = encode(tmp_path / "a.mp3", 5, [2])
    sound = Path(path).read_bytes()
    size = 60000
    tag = b"ID3\x03\x00\x00" + bytes([0, size >> 14 & 127, size >> 7 & 127, size & 127])
    Path(path).write_bytes(sound + tag + np.random.default_rng(3).bytes(size) + sound)
    audio = speech_collect.decode_audio(path)
    assert tones(audio) == pytest.approx([2, 7], abs=0.2)


@pytest.mark.parametrize("name", ["whisper_cpp", "mlx_whisper_be"])
def test_the_other_engines_read_on_too(tmp_path, name):
    from importlib import import_module

    path = damage(encode(tmp_path / "a.mp3", 20, [2, 17]), 3000)
    audio = import_module(f"core.backends.{name}")._decode_audio(path)
    assert type(audio) is np.ndarray and len(tones(audio)) == 2


@needs_ffmpeg
def test_a_chosen_track_of_a_damaged_file_is_prepared(tmp_path, monkeypatch):
    path = damage(encode(tmp_path / "a.m4a", 20, [2, 17]), 3000)
    monkeypatch.setattr(transcriber._checkpoint, "scratch_dir", lambda: tmp_path)
    task = TranscriptionTask(path)
    task.audio_track = 0
    with ExitStack() as media:
        assert transcriber._prepare_task_input(task, media)
        assert tones(speech_collect.decode_audio(task._prepared_audio)) == pytest.approx([2, 17], abs=0.1)


def test_the_log_names_skipped_packets(tmp_path):
    lines: list[str] = []
    whole = encode(tmp_path / "a.m4a", 20, [2])
    speech_collect.decode_audio(whole)
    transcriber._report_damage(whole, lines.append)
    assert lines == []
    speech_collect.decode_audio(damage(whole, 3000))
    transcriber._report_damage(whole, lines.append)
    assert len(lines) == 1 and "damaged audio packet" in lines[0]


@pytest.mark.parametrize("suffix", [".mkv", ".m4a", ".ts"])
def test_a_gap_in_the_middle_and_a_late_start_become_silence(tmp_path, suffix):
    path = encode(tmp_path / f"a{suffix}", 20, [2, 12], gap=(10.0, 5.0))
    audio = speech_collect.decode_audio(path)
    assert tones(audio) == pytest.approx([2, 17], abs=0.1)
    assert not audio[int(10.2 * 16000):int(14.8 * 16000)].any()


def test_a_clock_that_starts_again_or_jumps_by_hours_loses_nothing(tmp_path):
    part = Path(encode(tmp_path / "a.ts", 20, [2])).read_bytes()
    joined = tmp_path / "joined.ts"
    joined.write_bytes(part + part)
    assert tones(speech_collect.decode_audio(str(joined))) == pytest.approx([2, 22], abs=0.15)
    # A live recording does not announce its length, so nothing vouches for the ten hours.
    path = encode(tmp_path / "jump.mkv", 20, [2, 12], gap=(10.0, 36000.0), options={"live": "1"})
    assert tones(speech_collect.decode_audio(path)) == pytest.approx([2, 12], abs=0.1)


@pytest.mark.parametrize("suffix", [".mp3", ".m4a", ".mp2", ".ac3", ".mkv", ".ts"])
def test_an_ordinary_file_decodes_as_upstream(tmp_path, suffix):
    from faster_whisper.audio import decode_audio

    path = encode(tmp_path / f"a{suffix}", 30, [2, 17], rate=32000)
    np.testing.assert_array_equal(speech_collect.decode_audio(path), decode_audio(path))


def test_a_file_in_which_nothing_can_be_decoded_is_an_error(tmp_path):
    path = encode(tmp_path / "a.m4a", 5, [1])
    data = Path(path).read_bytes()
    where = data.index(b"mdat") + 4
    size = int.from_bytes(data[where - 8:where - 4], "big") - 8
    Path(path).write_bytes(data[:where] + b"\xff" * size + data[where + size:])
    with pytest.raises(av.error.FFmpegError):
        speech_collect.decode_audio(path)


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".mp3", ".mp2", ".ac3"])
def test_a_time_range_behind_the_damage_has_the_times_of_the_whole_file(tmp_path, suffix):
    path = damage(encode(tmp_path / f"a{suffix}", 20, [2, 17]), 30000)
    speech_collect.forget()  # a time range is cut without a decode of the whole file
    try:
        cut = transcriber._slice_audio_from(path, 15.0, tmp_path)
        assert tones(speech_collect.decode_audio(cut)) == pytest.approx([2], abs=0.2)
    finally:
        media_audio.drop_decoded_copies()


def test_an_ordinary_file_is_cut_directly(tmp_path):
    for suffix in (".mp3", ".mp2", ".ac3", ".aac"):
        path = encode(tmp_path / f"a{suffix}", 5, [2])
        assert media_audio.cut_source(path) == path
