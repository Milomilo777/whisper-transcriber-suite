"""Every step counts from the start of the media, also after a gap in its audio."""
from __future__ import annotations

from contextlib import ExitStack
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("av")
pytest.importorskip("faster_whisper")

from core import _checkpoint as cp, denoise, diarization, media_audio, speech_collect, transcriber as tr  # noqa: E402
from core.task import TranscriptionTask  # noqa: E402
from tests.core.test_damaged_audio import encode, tones  # noqa: E402
from tests.core.test_delayed_audio_timeline import _samples, needs_ffmpeg  # noqa: E402
from tests.core.test_transcription_endpoint_bounds import (  # noqa: E402, F401
    Segment, endpoint_case, install_model, output_task,
)


_CUT = tr._slice_audio_from  # the fixture replaces it


def _gapped(folder: Path, suffix: str = ".mkv") -> str:
    """Twenty seconds of sound; five seconds are missing after the tenth. Tones at 2 s and 17 s."""
    return encode(folder / f"gap{suffix}", 20, [2, 12], gap=(10.0, 5.0))


@needs_ffmpeg
@pytest.mark.parametrize("start", [0.0, 5.0, 12.0])
def test_every_reader_keeps_the_gap(tmp_path, start):
    from core.backends import cloud_stt, google_cloud_stt, nvidia_asr

    source = _gapped(tmp_path)
    want = [pytest.approx(tone - start, abs=0.1) for tone in (2, 17) if tone >= start]
    assert tones(_samples(tr._slice_audio_from(source, start, tmp_path))) == want
    assert tones(nvidia_asr._decode_window(source, start, 22.0)) == want
    assert tones(diarization._prepare_audio_16k_mono(source, clip=(start, None))[0]) == want
    for module in (cloud_stt, google_cloud_stt):
        piece = module._encode_chunk_flac(source, start, 22.0)
        try:
            assert tones(speech_collect.decode_audio(piece)) == want
        finally:
            os.unlink(piece)


@needs_ffmpeg
def test_a_whole_file_without_a_range_and_a_cleaned_copy_keep_the_gap(tmp_path):
    source = _gapped(tmp_path)
    assert tones(diarization._prepare_audio_16k_mono(source)[0]) == pytest.approx([2, 17], abs=0.1)
    clean = str(tmp_path / "clean.wav")
    assert denoise._apply_chain(source, clean, "highpass=f=80", duration_s=25.0)
    assert tones(_samples(clean)) == pytest.approx([2, 17], abs=0.1)


def test_gaps_are_found_without_decoding(tmp_path):
    for suffix in (".mkv", ".m4a", ".ts"):
        assert speech_collect.has_gaps(_gapped(tmp_path, suffix))
        assert not speech_collect.has_gaps(encode(tmp_path / f"plain{suffix}", 5, [1]))
    for suffix in (".mp3", ".aac", ".ac3", ".mp2"):
        assert not speech_collect.has_gaps(encode(tmp_path / f"plain{suffix}", 5, [1]))
    broken = tmp_path / "broken.mkv"
    broken.write_bytes(b"no media")
    assert not speech_collect.has_gaps(str(broken))


def _joined(folder: Path) -> str:
    part = Path(encode(folder / "a.ts", 20, [2])).read_bytes()
    (folder / "joined.ts").write_bytes(part * 2)
    return str(folder / "joined.ts")


@needs_ffmpeg
def test_a_joined_recording_is_cut_on_the_clock_of_the_decoder(tmp_path, monkeypatch):
    """Its clock starts again in the middle: FFmpeg cannot seek there."""
    monkeypatch.setattr(cp, "scratch_dir", lambda: tmp_path / "scratch")
    source = _joined(tmp_path)
    task = TranscriptionTask(source)
    with ExitStack() as media:
        assert tr._prepare_task_input(task, media)
        speech_collect.decode_audio(source)
        assert tones(_samples(tr._slice_audio_from(source, 15.0, tmp_path))) == pytest.approx([7], abs=0.15)
        assert tones(diarization._prepare_audio_16k_mono(source)[0]) == pytest.approx([2, 22], abs=0.15)
        assert len(list((tmp_path / "scratch").iterdir())) == 1
    assert not list((tmp_path / "scratch").iterdir())


_JOINED = [".mkv", ".webm", ".flac", ".ts", ".mp3", ".ogg"]


def _join(folder: Path, suffix: str) -> str:
    """20 s and 30 s in one file; tones at 2, 17, 25 and 45 s."""
    first = Path(encode(folder / f"a{suffix}", 20, [2, 17])).read_bytes()
    second = Path(encode(folder / f"b{suffix}", 30, [5, 25])).read_bytes()
    (folder / f"joined{suffix}").write_bytes(first + second)
    return str(folder / f"joined{suffix}")


@pytest.fixture
def copies(tmp_path, monkeypatch):
    monkeypatch.setattr(cp, "scratch_dir", lambda: tmp_path / "scratch")
    yield tmp_path / "scratch"
    media_audio.drop_decoded_copies()


@needs_ffmpeg
@pytest.mark.parametrize("suffix", _JOINED)
def test_noise_removal_keeps_both_parts_of_a_joined_recording(tmp_path, monkeypatch, copies, suffix):
    monkeypatch.setattr(denoise, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(denoise, "verdict", lambda before, after: (True, "fine"))
    source = _join(tmp_path, suffix)
    clean = denoise.denoise_audio(source, level="light", duration_s=20.0)
    assert clean != source
    assert tones(_samples(clean)) == pytest.approx([2, 17, 25, 45], abs=0.15)


@needs_ffmpeg
@pytest.mark.parametrize("suffix", _JOINED)
def test_a_range_of_a_joined_recording_holds_the_right_part(tmp_path, copies, suffix):
    source = _join(tmp_path, suffix)
    for start, end, want in ((24.0, 44.0, [1]), (10.0, 30.0, [7, 15]), (0.0, 20.0, [2, 17]), (40.0, 50.0, [5])):
        speech_collect.forget()  # each range may be the first step of a job
        cut = tr._cut_time_range(source, start, tmp_path, end)
        assert tones(_samples(cut)) == pytest.approx(want, abs=0.15), (start, end)
        assert tr._pcm_duration(cut) == pytest.approx(end - start, abs=0.15)


@needs_ffmpeg
@pytest.mark.parametrize("paid", [False, True])
def test_other_engines_get_both_parts_of_a_joined_recording(endpoint_case, tmp_path, monkeypatch, copies, paid):
    from core.backends import cloud_stt, nvidia_asr
    from core.backends.base import LanguageInfo

    heard, planned = [], []

    class Engine:
        def transcribe_to_segments(self, audio, *, duration, **kwargs):
            planned.append(duration)
            heard.append(tones(nvidia_asr._decode_window(audio, 0.0, 60.0)))
            piece = cloud_stt._encode_chunk_flac(audio, 20.0, 40.0)
            heard.append(tones(speech_collect.decode_audio(piece)))
            os.unlink(piece)
            return [{"start": 45.0, "end": 46.0, "text": "end"}], LanguageInfo("en", 0.9)

    source = _join(tmp_path, ".mkv")
    task = output_task(endpoint_case)
    task.file_path = source
    monkeypatch.setattr(tr, "get_duration", lambda path: 20.0)  # what the header of the first part says
    tr._transcribe_via_alt_backend("cloud_stt" if paid else "whisper_cpp", task, None, None, None, backend=Engine())
    assert heard == [pytest.approx([2, 17, 25, 45], abs=0.15), pytest.approx([5], abs=0.15)]
    # A paid engine still plans the announced length and asks before it sends much more.
    assert planned == [20.0 if paid else pytest.approx(50, abs=0.2)]
    assert endpoint_case.writes[-1][0]["start"] == 45.0


@needs_ffmpeg
@pytest.mark.parametrize("suffix, parts", [(".mkv", 2), (".ts", 3), (".mpg", 3)])  # FFmpeg reads two joined mkv
def test_each_part_of_a_joined_video_keeps_its_late_sound(tmp_path, suffix, parts):
    """The picture tells how long a part is and when it begins: 20 s each, the sound from 3 to 15 s."""
    from core.paths import bundled_binary

    part = tmp_path / f"part{suffix}"
    subprocess.run(
        [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", "color=size=64x64:rate=25:duration=20",
         "-itsoffset", "3", "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
         "-map", "0:v", "-map", "1:a", "-af", "volume=4", "-c:v", "mpeg2video", "-c:a", "mp2", str(part)],
        check=True, capture_output=True)
    joined = tmp_path / f"joined{suffix}"
    joined.write_bytes(part.read_bytes() * parts)
    speech_collect.write_decoded(str(joined), str(tmp_path / "copy.wav"))
    sound = _samples(str(tmp_path / "copy.wav"))
    loud = np.abs(sound[:len(sound) // 1600 * 1600].reshape(-1, 1600)).max(axis=1) > 0.1
    begins = [i / 10 for i in np.flatnonzero(loud) if i == 0 or not loud[i - 1]]
    assert begins == pytest.approx([3, 23, 43][:parts], abs=0.25)


def _video(folder: Path, seconds: float, begin: float, length: float, suffix: str) -> bytes:
    """A video with a tone from ``begin`` for ``length`` seconds; no audio track for a length of 0."""
    from core.paths import bundled_binary

    path = folder / f"p{suffix}"
    sound = ["-itsoffset", str(begin), "-f", "lavfi", "-i", f"sine=frequency=440:duration={length}",
             "-map", "0:v", "-map", "1:a", "-af", "volume=4", "-c:a", "mp2"] if length else []
    subprocess.run(
        [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"color=size=64x64:rate=25:duration={seconds}", *sound,
         "-c:v", "mpeg2video", "-bf", "2", str(path)], check=True, capture_output=True)
    return path.read_bytes()


@needs_ffmpeg
@pytest.mark.parametrize("suffix", [".ts", ".mpg"])
@pytest.mark.parametrize("parts, want", [
    ([(8, 1, 6)] * 4, [1, 9, 17, 25]),  # the clock steps back less than 10 s
    ([(8, 0, 5)] * 3, [0, 8, 16]),
    ([(8, 1, 6), (30, 2, 20)], [1, 10]),
    ([(20, 0, 0), (20, 3, 12)], [23]),
    ([(20, 0, 0), (20, 0, 15)], [20]),
    ([(20, 3, 12), (20, 0, 0), (20, 3, 12)], [3, 43]),
    ([(8, 1, 6), (5, 0, 0), (6, 0, 0), (8, 1, 6)], [1, 20]),
])
def test_short_and_silent_parts_of_a_joined_video_keep_their_length(tmp_path, suffix, parts, want):
    joined = tmp_path / f"joined{suffix}"
    joined.write_bytes(b"".join(_video(tmp_path, *part, suffix) for part in parts))
    speech_collect.forget()
    assert speech_collect.has_own_clock(str(joined))  # so that FFmpeg does not cut it
    sound = speech_collect.decode_audio(str(joined))
    loud = np.abs(sound[:len(sound) // 1600 * 1600].reshape(-1, 1600)).max(axis=1) > 0.1
    begins = [i / 10 for i in np.flatnonzero(loud) if i == 0 or not loud[i - 1]]
    assert begins == pytest.approx(want, abs=0.25)


@needs_ffmpeg
def test_an_ordinary_video_has_one_part(tmp_path, monkeypatch):
    """Pictures that are stored in another order, or seconds apart, are not a new clock."""
    from core.paths import bundled_binary

    pictures = []

    class Picture(speech_collect._Picture):
        def __init__(self):
            super().__init__()
            pictures.append(self)

    monkeypatch.setattr(speech_collect, "_Picture", Picture)
    for suffix, rate in ((".mkv", "25"), (".ts", "25"), (".mp4", "25"), (".avi", "25"), (".mkv", "1/7")):
        path = tmp_path / f"v{suffix}"
        subprocess.run(
            [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
             "testsrc=size=64x64:rate=25:duration=60", "-f", "lavfi", "-i", "sine=duration=60",
             "-r", rate, "-c:v", "libx264", "-bf", "8", "-pix_fmt", "yuv420p", str(path)],
            check=True, capture_output=True)
        speech_collect.forget()
        assert not speech_collect.has_own_clock(str(path))
        assert len(speech_collect.decode_audio(str(path))) / 16000 == pytest.approx(60, abs=0.2)
        assert speech_collect.decoding_of(str(path)).own_clock is False
    assert pictures and all(len(picture.parts) == 1 for picture in pictures)


def test_a_failed_copy_is_not_used_again(tmp_path, monkeypatch, copies):
    source = _joined(tmp_path)
    write = speech_collect.write_decoded

    def full(path, target, **kwargs):
        Path(target).write_bytes(b"half")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(speech_collect, "write_decoded", full)
    with pytest.raises(OSError):
        media_audio.cut_source(source)
    assert not list(copies.iterdir())
    monkeypatch.setattr(speech_collect, "write_decoded", write)
    assert tones(_samples(media_audio.cut_source(source))) == pytest.approx([2, 22], abs=0.15)


@needs_ffmpeg
@pytest.mark.parametrize("make, copied", [(_gapped, True), (_joined, True), (None, False)])
def test_vocal_separation_gets_the_silence_of_a_gap(tmp_path, monkeypatch, copies, make, copied):
    from core import separator

    source = make(tmp_path) if make else encode(tmp_path / "plain.mkv", 25, [2, 17])
    heard = []

    def demucs(path, out_dir, *, model, log=None):
        heard.append(path)
        wav = tr._slice_audio_from(path, 0.0, out_dir)
        os.rename(wav, out_dir / "vocals.wav")

    monkeypatch.setattr(separator, "is_available", lambda: True)
    monkeypatch.setattr(separator, "cache_dir", lambda: tmp_path / "stems")
    monkeypatch.setattr(separator, "_run_demucs_cli", demucs)
    stem = separator.separate_vocals(source)
    assert separator.separate_vocals(source) == stem and len(heard) == 1
    assert (heard[0] != source) is copied
    if make is _gapped:
        assert tones(_samples(heard[0])) == pytest.approx([2, 17], abs=0.1)
    # A stem that an earlier version made without the silence is not used.
    assert (Path(stem) == separator._cached_vocals_path(source, "htdemucs")) is not copied


def test_a_render_of_an_earlier_version_is_not_used(tmp_path):
    from core.paths import audio_cache_key

    source = encode(tmp_path / "plain.mkv", 5, [1])
    assert audio_cache_key(source, "light") not in str(denoise._cached_path(source, "light"))


def _saved(endpoint_case, source: str, timeline: str | None):
    task = output_task(endpoint_case)
    task.file_path = source
    tr._write_periodic_checkpoint(task, [{"start": 2.0, "end": 3.0, "text": "saved words"}], 3.0, "en", 0.9, None,
                                  transcription_completed=True)
    path = cp.checkpoint_path(source)
    data = cp.load_checkpoint(source)
    assert data["timeline"] == "media"
    if timeline is None:
        import json

        del data["timeline"]
        path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("gapped, timeline, resumed", [
    (True, None, False), (True, "media", True), (False, None, True),
])
def test_older_progress_of_a_file_with_gaps_is_kept_but_not_continued(
        endpoint_case, tmp_path, gapped, timeline, resumed):
    source = _gapped(tmp_path) if gapped else encode(tmp_path / "plain.mkv", 5, [1])
    path = _saved(endpoint_case, source, timeline)
    task, log = output_task(endpoint_case), []
    task.file_path = source
    assert tr.resume_transcription(task, log_cb=log.append) is resumed
    kept = [p for p in path.parent.iterdir() if p != path and "saved words" in p.read_text(encoding="utf-8")]
    assert bool(kept) is not resumed, kept
    assert any("leave out gaps" in line for line in log) is not resumed


@pytest.mark.usefixtures("tail_only_decoder")
@needs_ffmpeg
def test_a_resume_of_a_joined_recording_uses_the_same_clock(endpoint_case, tmp_path, monkeypatch):
    source = _joined(tmp_path)
    task = output_task(endpoint_case)
    task.file_path = source
    speech_collect.decode_audio(source)
    tr._write_periodic_checkpoint(task, [{"start": 2.0, "end": 3.0, "text": "x"}], 15.0, "en", 0.9, None)
    assert cp.load_checkpoint(source)["timeline"] == "decoder"
    speech_collect.forget()  # another process
    heard = []

    def cut(path, start, folder, end_seconds=None):
        heard.append(tones(_samples(_CUT(path, start, tmp_path, end_seconds))))
        raise RuntimeError("enough")

    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    install_model(monkeypatch, [Segment(0.0, 1.0)])
    again = output_task(endpoint_case)
    again.file_path = source
    assert not tr.resume_transcription(again)
    assert heard == [pytest.approx([7], abs=0.15)]


@needs_ffmpeg
def test_a_range_in_the_second_part_of_a_joined_recording_is_found(tmp_path):
    source = _joined(tmp_path)
    total = len(speech_collect.decode_audio(source)) / 16000
    speech_collect.forget()  # nothing is known about the file before its range is cut
    try:
        cut = tr._cut_time_range(source, 20.5, tmp_path, None)
        assert tones(_samples(cut)) == pytest.approx([1.5], abs=0.15)
        assert tr._pcm_duration(tr._cut_time_range(source, total + 5, tmp_path, None), include_empty=True) == 0
    finally:
        media_audio.drop_decoded_copies()


@needs_ffmpeg
@pytest.mark.parametrize("step", ["range", "denoise", "demucs"])
@pytest.mark.parametrize("during", ["clock", "decode"])
@pytest.mark.parametrize("engine", ["faster_whisper", "whisper_cpp"])
def test_a_cancelled_job_does_not_wait_for_the_decoded_copy(
    tmp_path, monkeypatch, copies, endpoint_case, step, during, engine,
):
    """A joined recording is read through before a range is cut or noise is removed."""
    from core import separator

    source = _joined(tmp_path)
    task = output_task(endpoint_case)
    task.file_path = source
    if step == "range":
        task.clip_start, task.clip_end = 21.0, 25.0
    tr.config.update({"denoise_enabled": step == "denoise", "denoise_level": "light",
                      "demucs_enabled": step == "demucs", "transcribe_backend": engine})
    monkeypatch.setattr(separator, "is_available", lambda: True)
    monkeypatch.setattr(tr, "_slice_audio_from", _CUT)
    install_model(monkeypatch, [])
    ran = []

    def recognise(*args, **_kwargs):
        ran.append(args)
        raise AssertionError("a cancelled job must not recognise anything")

    monkeypatch.setattr(tr.MODEL, "transcribe", recognise)
    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **k: tr.MODEL)
    monkeypatch.setattr(tr, "_get_alt_backend", lambda *a, **k: SimpleNamespace(transcribe_to_segments=recognise))

    target = "_read_packet_clock" if during == "clock" else "write_decoded"
    real, checks = getattr(speech_collect, target), [0]

    def watched(*args, **kwargs):
        task.cancelled = True
        args = list(args)
        check = kwargs.pop("check", None) or args.pop(1)

        def counted():
            checks[0] += 1
            check()
        if during == "clock":
            return real(args[0], counted, *args[1:])
        return real(*args, check=counted, **kwargs)

    monkeypatch.setattr(speech_collect, target, watched)
    try:
        tr.transcribe(task)
    except media_audio.AudioPreparationCancelled:
        pass  # the worker ends it as cancelled
    assert checks[0] == 1 and not ran
    assert speech_collect.decoding_of(source) is None and not speech_collect._clocks.get(source, (0, 0))[during == "clock"]
    assert not media_audio._decoded_copies and not list(tmp_path.glob("scratch/*"))
    assert media_audio.job_cancelled.get()() is False
    assert not endpoint_case.writes
