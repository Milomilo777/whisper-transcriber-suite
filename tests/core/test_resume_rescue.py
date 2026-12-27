"""A resumed run reads skipped speech again in the whole transcript, like a run that was not stopped."""
from __future__ import annotations

import hashlib
import os
import shutil
import time
import types

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.paths import AudioInputChanged
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

SAVED = [{"start": 0.0, "end": 4.0, "text": "before the gap"}, {"start": 40.0, "end": 50.0, "text": "after it"}]
FOUND = {"start": 5.0, "end": 9.0, "text": "speech that was skipped"}


@pytest.mark.parametrize("when", ["window", "cancel", "fallback", "preflight", "normal"])
def test_pause_during_voice_preparation(endpoint_case, monkeypatch, tmp_path, when):
    from tests.core.test_vocal_split import _worker

    task = output_task(endpoint_case)
    marker = tmp_path / "second"
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    monkeypatch.setattr("core.separator.cache_dir", lambda: tmp_path / "voice")
    monkeypatch.setattr("core.separator.is_available", lambda: False)
    _worker(monkeypatch, """
from core import vocal_split as v
from pathlib import Path
def render(source, target, model, report):
    report(0.20)
    Path(source).with_name("second").touch()
    raise RuntimeError("test fallback")
v._separate = render
sys.exit(v.main())
""")
    pauses, decoding = [], []

    def log(message):
        if (when in ("window", "cancel") and "20%" in message
                or when == "fallback" and "test fallback" in message):
            task.paused = True

    def paused(value):
        if value:
            time.sleep(0.3)
            pauses.append(marker.exists())
            task.cancelled = when == "cancel"
            task.paused = False

    def prior(*args, **kwargs):
        if when == "preflight":
            task.paused = True

    prepare = tr._prepare_transcription_audio

    def prepare_unpaused(*a, **kw):
        assert not task.paused
        return prepare(*a, **kw)

    install_model(monkeypatch, [Segment(0, 1)])
    decode = tr.MODEL.transcribe

    def transcribe(*a, **kw):
        decoding.append(task.paused)
        return decode(*a, **kw)

    monkeypatch.setattr(tr, "set_job_paused", paused)
    monkeypatch.setattr(tr, "_prepare_transcription_audio", prepare_unpaused)
    monkeypatch.setattr(tr, "_apply_language_prior", prior)
    monkeypatch.setattr(tr.MODEL, "transcribe", transcribe)
    tr.transcribe(task, log_cb=log)
    assert decoding == ([] if when == "cancel" else [False])
    assert pauses == ([] if when == "normal" else [when in ("fallback", "preflight")])
    assert marker.exists() == (when != "cancel")
    assert bool(endpoint_case.writes) == (when != "cancel")


def _other_content(path):
    """Another recording of the same length: a new write time alone does not stop a job."""
    with open(path, "r+b") as stream:
        data = stream.read()
        stream.seek(0)
        stream.write(bytes(byte ^ 1 for byte in data))
    os.utime(path, (1, 1))


def test_recording_replaced_in_preflight_pause(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0, 1)])
    monkeypatch.setattr(tr, "_apply_language_prior", lambda *a, **kw: setattr(task, "paused", True))

    def replace(paused):
        if paused:
            _other_content(task.file_path)
            task.paused = False

    monkeypatch.setattr(tr, "set_job_paused", replace)
    monkeypatch.setattr(tr.MODEL, "transcribe", lambda *a, **kw: pytest.fail("read changed input"))
    with pytest.raises((AudioInputChanged, RuntimeError), match="changed"):
        tr.transcribe(task)


@pytest.mark.parametrize("phase", ["voice", "denoise", "worker.language", "worker.segments"])
def test_prepared_path_replaced_during_pause(endpoint_case, monkeypatch, tmp_path, phase):
    task = output_task(endpoint_case)
    prepared = tmp_path / "صدای‌من 音声.wav"
    prepared.write_bytes(b"voice")
    other = tmp_path / "other.wav"
    other.write_bytes(b"other")
    install_model(monkeypatch, [Segment(0, 1)])
    monkeypatch.setitem(tr.config, "demucs_enabled", True)

    def separate(*args, **kwargs):
        task.paused = phase == "voice"
        return str(prepared)

    def denoise(path, **kwargs):
        task.paused = phase == "denoise"
        return path, ""

    def announce(job, name, *args, **kwargs):
        if name == phase:
            job.paused = True

    def replace(paused):
        if paused:
            other.replace(prepared)
            task.paused = False

    def decode(*args, **kwargs):
        pytest.fail("decoder received a different render")

    monkeypatch.setattr("core.separator.separate_vocals", separate)
    monkeypatch.setattr(tr, "_maybe_denoise", denoise)
    monkeypatch.setattr(tr, "_clue_phase", announce)
    monkeypatch.setattr(tr, "set_job_paused", replace)
    monkeypatch.setattr(tr.MODEL, "transcribe", decode)
    if phase == "worker.segments":
        monkeypatch.setitem(tr.config, "transcribe_backend", "whisper_cpp")
        monkeypatch.setattr(tr, "_get_alt_backend", lambda *a, **kw: types.SimpleNamespace(transcribe_to_segments=decode))
    with pytest.raises((AudioInputChanged, RuntimeError), match="changed"):
        tr.transcribe(task)
    assert not other.exists() and not endpoint_case.writes


def test_cancel_in_pause_before_resume_decode(run, monkeypatch):
    def pause(message):
        if "transcribing tail slice" in message:
            run.task.paused = True

    def cancel(paused):
        if paused:
            run.task.cancelled = True

    monkeypatch.setattr(tr, "set_job_paused", cancel)
    monkeypatch.setattr(tr.MODEL, "transcribe", lambda *a, **kw: pytest.fail("started while paused"))
    assert tr.resume_transcription(run.task, log_cb=pause)
    assert run.task.cancelled and not run.case.writes
    assert cp.load_checkpoint(run.task.file_path)["segments"] == SAVED


@pytest.fixture
def run(endpoint_case, monkeypatch):  # noqa: F811
    """Resume a 60-second file whose saved half has a gap; ``rescue`` stands for the second reading."""
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.0)
    monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (cursor, ""))
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0.0, 9.0, "the rest")], duration=10.0)
    tr._write_periodic_checkpoint(task, SAVED, 50.0, "en", 0.99, None)

    def resume(rescue):
        monkeypatch.setattr(tr, "_rescue_collapsed", rescue)
        return tr.resume_transcription(task)

    return types.SimpleNamespace(task=task, resume=resume, case=endpoint_case, seen=[])


def _texts(cues):
    return [cue["text"] for cue in cues]


def test_the_whole_transcript_is_checked_on_the_whole_recording(run):
    def rescue(task, segments, audio_path, kwargs, want_words, language, duration, *a, **kw):
        run.seen.append((_texts(segments), audio_path, language, duration))
        kw["check_input"]()
        return [segments[0], dict(FOUND), *segments[1:]]

    assert run.resume(rescue)
    assert run.seen == [(["before the gap", "after it", "the rest"], run.task.file_path, "en", 60.0)]
    assert _texts(run.case.writes[-1]) == ["before the gap", FOUND["text"], "after it", "the rest"]


def test_a_transcript_without_a_gap_is_left_alone(run, monkeypatch):
    def no_gaps(segments, duration, origin, audio_end):
        assert origin == 0 and duration == audio_end == 60
        return []

    monkeypatch.setattr("core.collapse_rescue.find_suspect_spans", no_gaps)
    monkeypatch.setattr(tr, "_maybe_denoise", lambda path, **kw: run.seen.append(path) or (path, ""))
    assert run.resume(lambda *a, **kw: pytest.fail("nothing to read again"))
    assert run.seen == [run.task.file_path]
    assert _texts(run.case.writes[-1]) == ["before the gap", "after it", "the rest"]


@pytest.mark.parametrize("mode", ["filtered", "clean", "cancel"])
def test_resume_measures_noise_before_cutting_the_tail(run, monkeypatch, tmp_path, mode):
    monkeypatch.setitem(tr.config, "denoise_enabled", True)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.collapse_rescue.find_suspect_spans", lambda *a: [])
    cached = tmp_path / "clean.wav"
    cached.write_bytes(b"filtered full recording")
    slice_audio = tr._slice_audio_from

    def denoise(path, **kwargs):
        run.seen.append(("measure", path, kwargs["duration_s"], kwargs["cache"]))
        run.task.cancelled = mode == "cancel"
        return path if mode == "clean" else str(cached)

    def cut(path, start, directory):
        run.seen.append(("cut", path, start))
        return slice_audio(path, start, directory)

    monkeypatch.setattr("core.denoise.denoise_audio", denoise)
    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    assert run.resume(lambda *a, **kw: pytest.fail("no gaps"))
    expected = [("measure", run.task.file_path, 60.0, True)]
    if mode == "cancel":
        assert cp.load_checkpoint(run.task.file_path)["segments"] == SAVED
        assert not run.case.writes
    else:
        expected.append(("cut", run.task.file_path if mode == "clean" else str(cached), 50.0))
        assert run.case.writes[-1][-1]["start"] == 50.0
    assert run.seen == expected
    assert cached.exists() and not (tmp_path / "tail.wav").exists()


@pytest.mark.parametrize("replaced", ["the prepared sound", "the recording"])
def test_the_second_reading_hears_the_prepared_sound(run, monkeypatch, tmp_path, replaced):
    prepared = tmp_path / "prepared.wav"
    prepared.write_bytes(b"clean")
    run.task.vocal_render = "speech-clock-1:" + hashlib.sha256(b"clean").hexdigest()
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kw: str(prepared)
                        if path == run.task.file_path else path)

    def rescue(task, segments, audio_path, *a, **kw):
        run.seen.append(audio_path)
        kw["check_input"]()
        if replaced == "the recording":
            _other_content(task.file_path)
        else:
            prepared.write_bytes(b"another recording")
        with pytest.raises(AudioInputChanged):
            kw["check_input"]()
        return segments

    assert run.resume(rescue)
    assert run.seen == [str(prepared)]


def test_a_replaced_recording_is_not_read(run):
    def rescue(task, segments, *a, **kw):
        _other_content(task.file_path)
        with pytest.raises(AudioInputChanged):
            kw["check_input"]()
        run.seen.append("checked")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run.resume(rescue)
    assert run.seen == ["checked"]


def test_a_cancel_during_the_second_reading_keeps_everything_and_can_go_on(run):
    def rescue(task, segments, *a, **kw):
        task.cancelled = True
        return [segments[0], dict(FOUND), *segments[1:]]

    assert run.resume(rescue)
    saved = cp.load_checkpoint(run.task.file_path)
    assert _texts(saved["segments"]) == ["before the gap", FOUND["text"], "after it", "the rest"]
    assert not saved.get("transcription_completed") and not run.case.writes


def test_a_crash_after_the_second_reading_keeps_the_first_one(run, monkeypatch):
    enforce = tr._enforce_audio_end

    def fail(task, segments, **kw):
        if len(segments) == 4:
            raise MemoryError
        return enforce(task, segments, **kw)

    monkeypatch.setattr(tr, "_enforce_audio_end", fail)
    with pytest.raises(MemoryError):
        run.resume(lambda task, segments, *a, **kw: [segments[0], dict(FOUND), *segments[1:]])
    assert _texts(cp.load_checkpoint(run.task.file_path)["segments"]) == ["before the gap", "after it", "the rest"]


SPOKEN = [(0.0, 4.0, "before the gap"), (40.0, 50.0, "after the long gap here"), (50.0, 60.0, "the rest of it")]
SKIPPED = [(10.0, 20.0, "one line that was skipped early"), (62.0, 71.0, "one line right after the rest"),
           (78.0, 84.0, "words the engine skipped too"), (84.0, 90.0, "at the very end of it")]


@pytest.mark.parametrize("resumed", [False, True])
def test_a_cancel_after_the_end_was_read_again_neither_doubles_nor_loses_a_line(
    endpoint_case, monkeypatch, tmp_path, resumed,  # noqa: F811
):
    """The next resume goes on behind the lines that were found, and still finds the gaps before them."""
    from core import collapse_rescue as cr

    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 110.0)
    begins: dict[str, float] = {}
    engine_hears = [*SPOKEN]

    def cut(source, start, directory, **kwargs):
        path = tmp_path / f"tail{len(begins)}.wav"
        path.write_bytes(endpoint_case.audio.read_bytes())
        begins[str(path)] = start
        return str(path)

    class Model:
        def transcribe(self, audio, **kwargs):
            begin = begins.get(str(audio), 0.0)
            return iter([Segment(a - begin, b - begin, text) for a, b, text in engine_hears if a >= begin]), (
                types.SimpleNamespace(language="en", language_probability=0.9, duration=110.0 - begin,
                                      duration_after_vad=1.0))

    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    monkeypatch.setattr(tr, "MODEL", Model())
    first_run = True

    def rescue(task, segments, *a, **kw):
        def read(start, end):
            if first_run and start < 40:
                task.cancelled = True  # the end is read first
            return [{"start": a, "end": b, "text": text} for a, b, text in SKIPPED
                    if start <= a < end and not (first_run and a == 62.0)]

        return cr.rescue(segments, 110.0, lambda start, end: [
            (a, b) for a, b, _text in SKIPPED if start <= a < end], read, lambda: task.cancelled)[0]

    monkeypatch.setattr(tr, "_rescue_collapsed", rescue)
    task = output_task(endpoint_case)
    if resumed:
        tr._write_periodic_checkpoint(task, [{"start": a, "end": b, "text": text} for a, b, text in SPOKEN[:2]],
                                      50.0, "en", 0.99, None)
        assert tr.resume_transcription(task)
    else:
        tr.transcribe(task)
    saved = cp.load_checkpoint(task.file_path)
    assert _texts(saved["segments"]) == [text for _a, _b, text in SPOKEN + SKIPPED[2:]]
    assert not saved.get("transcription_completed") and saved["last_end_time"] == 90.0

    first_run, engine_hears = False, SPOKEN + SKIPPED[2:]
    assert tr.resume_transcription(output_task(endpoint_case))
    assert _texts(endpoint_case.writes[-1]) == [text for _a, _b, text in sorted(SPOKEN + SKIPPED)]


def test_a_second_reading_that_adds_nothing_at_the_end_keeps_the_position(run, monkeypatch):
    """A last line may stand longer than the sound that was decoded for it."""
    decoded = tr.segment_decode_end
    monkeypatch.setattr(tr, "segment_decode_end", lambda *args: decoded(*args) - 1.0)

    def rescue(task, segments, *a, **kw):
        task.cancelled = True
        return [segments[0], dict(FOUND), *segments[1:]]

    assert run.resume(rescue)
    saved = cp.load_checkpoint(run.task.file_path)
    assert saved["segments"][-1]["end"] == 59.0 and saved["last_end_time"] == 58.0


def test_a_cancel_in_the_post_steps_of_a_resumed_run_saves_the_finished_lines(run, monkeypatch):
    def post(task, segments, *a):
        segments[0] = {**segments[0], "text": "corrected"}
        task.cancelled = True
        return 0

    monkeypatch.setattr(tr, "tidy_decoded_times", lambda cues: [{**cue, "tidy": True} for cue in cues])
    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    assert run.resume(lambda task, segments, *a, **kw: segments)
    saved = cp.load_checkpoint(run.task.file_path)
    assert saved["transcription_completed"] and all(cue.get("tidy") for cue in saved["segments"])
    assert _texts(saved["segments"]) == ["before the gap", "after it", "the rest"]


def test_a_cancel_between_the_two_sound_steps_ends_the_check(run, monkeypatch):
    run.task.vocal_render = "speech-clock-1:" + "0" * 64
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)

    def separate(path, **kw):
        run.task.cancelled = path == run.task.file_path
        return path

    monkeypatch.setattr("core.separator.separate_vocals", separate)
    monkeypatch.setattr(tr, "_maybe_denoise", lambda path, **kw: run.seen.append(run.task.cancelled) or (path, ""))
    assert run.resume(lambda *a, **kw: pytest.fail("cancelled"))
    assert run.task.cancelled and not run.seen  # cancelled before even making the slice
    assert cp.load_checkpoint(run.task.file_path)["segments"] == SAVED


@pytest.mark.parametrize("mode", ["raw", "match", "different", "missing", "legacy", "selective"])
def test_resume_uses_the_actual_full_render(run, monkeypatch, tmp_path, mode):
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    stem = tmp_path / "音声.wav"
    stem.write_bytes(b"full" if mode in ("match", "selective") else b"different")
    expected = "speech-clock-1:" + hashlib.sha256(b"full").hexdigest()
    previous = expected.replace("speech-clock-1", "music-parts-2")
    run.task.vocal_render = {"raw": "raw", "legacy": "", "selective": previous}.get(mode, expected)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    run.task.vocal_render = ""  # simulate a restart
    slice_audio = tr._slice_audio_from

    def separate(path, **kw):
        run.seen.append(("render", path))
        return path if mode == "missing" else str(stem)

    def cut(path, *args, **kw):
        run.seen.append(("cut", path))
        return slice_audio(path, *args, **kw)

    monkeypatch.setattr("core.separator.separate_vocals", separate)
    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    done = run.resume(lambda task, segments, *a, **kw: segments)
    if mode == "raw":
        assert done and run.seen == [("cut", run.task.file_path)]
    elif mode == "match":
        assert done and run.seen == [("render", run.task.file_path), ("cut", str(stem))]
    else:
        if mode == "selective":
            assert not run.seen
        assert not done and not run.case.writes and not any(k == "cut" for k, _ in run.seen)
        assert any("before the gap" in p.read_text(encoding="utf8") for p in cp.partials_dir().rglob("*.json*"))


def test_missing_stem_after_success_falls_back(run, monkeypatch, tmp_path):
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kw: str(tmp_path / "lost.wav"))
    assert tr._vocal_input(run.task, run.seen.append) == run.task.file_path
    assert run.task.vocal_render == "raw" and "WARN" in run.seen[-1]


def test_late_probe_does_not_move_a_render_twice(run, monkeypatch, tmp_path):
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    stem = tmp_path / "voice.wav"
    stem.write_bytes(b"full")
    run.task.vocal_render = "speech-clock-1:" + hashlib.sha256(b"full").hexdigest()
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kwargs: str(stem))
    monkeypatch.setattr(tr.media_audio, "audio_delay", lambda path: 3.0)
    monkeypatch.setattr(tr.media_audio, "prepare_audio_track", lambda *a: (_ for _ in ()).throw(OSError()))
    assert run.resume(lambda task, segments, *a, **kw: segments)
    assert run.case.writes[-1][0]["start"] == 0
    assert run.case.writes[-1][-1]["start"] == 50


def test_mac_correction_failure_keeps_decoded_text(endpoint_case, monkeypatch):
    from types import SimpleNamespace
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0., 1., "می‌روم 中文")])
    monkeypatch.setattr(tr, "sys", SimpleNamespace(platform="darwin", frozen=True))
    monkeypatch.setattr(tr, "_preload_mac_export", lambda formats: None)

    def broken(*args):
        raise ImportError("unavailable")

    monkeypatch.setattr(tr._corrections, "parse", broken)
    with pytest.raises(RuntimeError, match="Reopen"):
        tr.transcribe(task)
    assert not endpoint_case.writes
    assert cp.load_checkpoint(task.file_path)["segments"][0]["text"] == "می‌روم 中文"


@pytest.mark.parametrize("stage", ["original", "vocals", "track", "denoise"])
def test_processing_names_recording(endpoint_case, monkeypatch, stage):
    from app.domain.status_line import status_line
    from core.sample_clip import bundled_clip_path

    clip = bundled_clip_path()
    assert clip
    case = endpoint_case
    case.audio = case.audio.with_name("صدای‌من 音声.mp3")
    shutil.copyfile(clip, case.audio)
    task = output_task(case)
    copy = case.audio.with_name("fc782_vocals.wav")
    copy.write_bytes(case.audio.read_bytes())
    if stage == "vocals":
        monkeypatch.setitem(tr.config, "demucs_enabled", True)
        monkeypatch.setattr("core.separator.separate_vocals", lambda *a, **kw: str(copy))
    elif stage == "track":
        task._prepared_audio = str(copy)
    elif stage == "denoise":
        monkeypatch.setattr(tr, "_maybe_denoise", lambda *a, **kw: (str(copy), str(copy)))
    install_model(monkeypatch, [Segment(0, 1)])
    messages = []
    tr.transcribe(task, log_cb=messages.append)
    line, = [m for m in messages if "Processing: " in m]
    assert line.endswith(f"Processing: {task.file_path}")
    assert status_line(line) == f"Transcribing {case.audio.name}…"


def test_resume_names_recording(run):
    messages = []
    assert tr.resume_transcription(run.task, log_cb=messages.append)
    line, = [m for m in messages if "transcribing tail slice" in m]
    assert line.endswith(run.task.file_path)


def test_resume_gap_uses_the_same_noise_render(run, monkeypatch, tmp_path):
    cached = tmp_path / "صدای‌من.wav"
    cached.write_bytes(b"filtered")
    calls = []

    def denoise(path, **kw):
        calls.append(path)
        return (str(cached) if len(calls) == 1 else path), ""

    def rescue(task, rows, path, *args, **kw):
        run.seen.append((path, kw["original_audio"]))
        kw["check_input"]()
        return rows

    monkeypatch.setattr(tr, "_maybe_denoise", denoise)
    assert run.resume(rescue)
    assert calls == [run.task.file_path]
    assert run.seen == [(str(cached), run.task.file_path)]


def test_resume_rejects_noise_render_swapped_during_slice(run, monkeypatch, tmp_path):
    cached = tmp_path / "filtered.wav"
    cached.write_bytes(b"full render")
    cut = tr._slice_audio_from

    def replace(path, start, directory):
        cached.write_bytes(b"another recording")
        return cut(path, start, directory)

    monkeypatch.setattr(tr, "_maybe_denoise", lambda *a, **kw: (str(cached), ""))
    monkeypatch.setattr(tr, "_slice_audio_from", replace)
    monkeypatch.setattr(tr.MODEL, "transcribe", lambda *a, **kw: pytest.fail("read changed render"))
    with pytest.raises(AudioInputChanged):
        run.resume(lambda *a, **kw: pytest.fail("ran rescue"))
    assert not run.case.writes and not (tmp_path / "tail.wav").exists()
