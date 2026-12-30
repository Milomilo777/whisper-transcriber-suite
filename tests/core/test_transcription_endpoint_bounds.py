"""Decoded endpoints respect known media bounds without losing decoded text."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
import json
import threading
from pathlib import Path
import re
from types import SimpleNamespace
from typing import NamedTuple
import wave

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.task import TranscriptionTask


class Word(NamedTuple):
    start: float
    end: float
    word: str = "last"
    probability: float = 0.9


class Segment(NamedTuple):
    start: float
    end: float
    text: str = "last words"
    words: object = None


@pytest.fixture
def endpoint_case(monkeypatch, tmp_path):
    audio = tmp_path / "input.wav"
    with wave.open(str(audio), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(b"\0\0" * 39808)
    with wave.open(str(audio), "rb") as source:
        duration = source.getnframes() / source.getframerate()
    assert duration == 2.488
    cfg = {**tr.config, "transcribe_backend": "faster_whisper",
           "model_path": "fake-model", "model_size": "small", "batch_size": 1,
           "word_timestamps": True, "demucs_enabled": False,
           "denoise_enabled": False, "loop_guard_repeats": 0,
           "output_filename_template": "{base}.{ext}"}
    monkeypatch.setattr(tr, "config", cfg)
    monkeypatch.setattr(tr, "_runtime_overrides_scope", lambda task: nullcontext(cfg))
    monkeypatch.setattr(cp, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(tr, "get_duration", lambda path: duration)
    # Its length counts only on a trusted volume, so it would depend on where the temporary folder is.
    monkeypatch.setattr(tr.media_audio, "track_and_duration", lambda path: (None, None))
    monkeypatch.setattr(tr, "require_audio_stream", lambda path: None)
    monkeypatch.setattr(tr, "MODEL_READY", True)
    monkeypatch.setattr(tr, "MODEL_ERROR", None)
    monkeypatch.setattr(tr, "PIPELINE", None)
    monkeypatch.setattr(tr, "device", "cpu")
    monkeypatch.setattr(tr, "_EFFECTIVE_DEVICE", "cpu")
    monkeypatch.setattr(tr, "_apply_language_prior", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "_rescue_collapsed", lambda task, data, *a, **kw: data)
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *a, **kw: 0)
    chapter_writer = tr._write_chapter_sidecar
    monkeypatch.setattr(tr, "_write_chapter_sidecar", lambda *a, **kw: None)
    writes = []
    write_outputs = tr._write_outputs

    def write(base, segments, *args, **kwargs):
        writes.append(deepcopy(segments))
        return write_outputs(base, segments, *args, **kwargs)

    monkeypatch.setattr(tr, "_write_outputs", write)

    def slice_audio(source, start, directory, **kwargs):
        tail = tmp_path / "tail.wav"
        tail.write_bytes(audio.read_bytes())
        return str(tail)

    monkeypatch.setattr(tr, "_slice_audio_from", slice_audio)
    return SimpleNamespace(audio=audio, duration=duration, writes=writes, chapter_writer=chapter_writer)


def install_model(monkeypatch, segments, *, duration=2.488):
    class Model:
        def transcribe(self, audio, **kwargs):
            return iter(segments), SimpleNamespace(
                language="en", language_probability=0.9, duration=duration,
                duration_after_vad=0.1,
            )

    monkeypatch.setattr(tr, "MODEL", Model())


def output_task(case):
    task = TranscriptionTask(str(case.audio))
    task.output_formats = ["srt", "json", "txt"]
    return task


def assert_written_bound(case, task, start, end):
    assert len(case.writes[-1]) == 1
    segment = case.writes[-1][0]
    assert segment["text"] == "last words"
    assert segment["start"] == pytest.approx(start)
    assert segment["end"] == pytest.approx(end)
    assert 0 <= segment["start"] < segment["end"] <= end
    words = segment["words"]
    assert [word["word"] for word in words] == ["last"]
    assert all(start <= word["start"] <= word["end"] <= end for word in words)
    json_path = next(Path(path) for path in task.output_paths if path.endswith(".json"))
    assert json.loads(json_path.read_text(encoding="utf-8"))[0]["end"] == pytest.approx(end)
    srt_path = next(Path(path) for path in task.output_paths if path.endswith(".srt"))
    assert "last words" in srt_path.read_text(encoding="utf-8")
    txt_path = next(Path(path) for path in task.output_paths if path.endswith(".txt"))
    assert "last words" in txt_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("clip", [None, (0.5, 1.488), (0.5, None), (0.5, 99.0)])
def test_saved_segment_and_words_stop_at_selected_audio_end(endpoint_case, monkeypatch, clip):
    case = endpoint_case
    task = output_task(case)
    offset = clip[0] if clip else 0.0
    end = min(clip[1], case.duration) if clip and clip[1] else case.duration
    start = end - 0.348
    install_model(monkeypatch, [Segment(start - offset, end - offset + 0.632,
                                       words=[Word(start - offset + 0.1,
                                                   end - offset + 0.632)])], duration=end - offset)
    if clip:
        task.clip_start, task.clip_end = clip
    tr.transcribe(task)
    assert_written_bound(case, task, start, end)


def test_progress_log_uses_the_bounded_cue_time(endpoint_case, monkeypatch):
    case = endpoint_case
    install_model(monkeypatch, [Segment(2.14, 3.12, words=[Word(2.3, 3.12)])])
    task = output_task(case)
    log = []
    tr.transcribe(task, log_cb=log.append)
    assert_written_bound(case, task, 2.14, case.duration)
    cues = [line for line in log if " --> " in line]
    assert cues == ["[file=input.wav] [100%] 00:00:02 --> 00:00:02 | last words"]


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resumed", [False, True])
def test_finished_speed_uses_the_audio_end_instead_of_the_decoded_overhang(
    endpoint_case, monkeypatch, resumed,
):
    from itertools import count

    from app.domain.speed_text import task_summary_text

    case = endpoint_case
    duration = 34.0
    with wave.open(str(case.audio), "wb") as source:
        source.setparams((1, 2, 16000, 0, "NONE", ""))
        source.writeframes(b"\0\0" * int(duration * 16000))
    monkeypatch.setattr(tr, "get_duration", lambda path: duration)
    task = output_task(case)
    offset = 10.0 if resumed else 0.0
    start, end = 33.0 - offset, 35.0 - offset
    install_model(monkeypatch, [Segment(start, end, words=[Word(start, end)])], duration=duration - offset)
    clock = count().__next__
    meter_type = tr._speed_meter.SpeedMeter
    monkeypatch.setattr(tr._speed_meter, "SpeedMeter", lambda *args: meter_type(*args, clock=clock))
    if resumed:
        tr._write_periodic_checkpoint(task, [{"start": 0, "end": offset, "text": "prior"}],
                                      offset, "en", 0.9, None)
        assert tr.resume_transcription(task)
        assert [cue["text"] for cue in case.writes[-1]] == ["prior", "last words"]
    else:
        log = []
        tr.transcribe(task, log_cb=log.append)
        assert_written_bound(case, task, 33.0, duration)
        assert "[file=input.wav] [100%] 00:00:33 --> 00:00:34 | last words" in log
    assert case.writes[-1][-1]["end"] == duration
    assert task_summary_text(task).startswith(f"{int(duration - offset)} s of audio transcribed")


def test_periodic_and_completed_checkpoints_keep_bounded_end(endpoint_case, monkeypatch):
    case = endpoint_case
    install_model(monkeypatch, [Segment(2.14, 3.12, words=[Word(2.3, 3.12)])])
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 1)
    recorded = []
    original = tr._write_periodic_checkpoint

    def checkpoint(task, segments, cursor, *args, **kwargs):
        recorded.append((deepcopy(segments), cursor))
        return original(task, segments, cursor, *args, **kwargs)

    monkeypatch.setattr(tr, "_write_periodic_checkpoint", checkpoint)
    tr.transcribe(output_task(case))
    assert len(recorded) >= 2
    assert all(segments[-1]["end"] <= case.duration and cursor <= case.duration
               for segments, cursor in recorded)
    assert all(segments[-1]["text"] == "last words" for segments, _ in recorded)


@pytest.mark.usefixtures("tail_only_decoder")
def test_resume_tail_caps_after_offset_on_original_timeline(endpoint_case, monkeypatch):
    case = endpoint_case
    task = output_task(case)
    tr._write_periodic_checkpoint(task, [{"start": 0, "end": 1, "text": "prior"}],
                                  1, "en", 0.9, None)
    install_model(monkeypatch, [Segment(1.14, 2.12, words=[Word(1.3, 2.12)])],
                  duration=case.duration - 1)
    assert tr.resume_transcription(task)
    assert [seg["text"] for seg in case.writes[-1]] == ["prior", "last words"]
    assert case.writes[-1][0] == {"start": 0, "end": 1, "text": "prior"}
    last = case.writes[-1][-1]
    assert last["start"] == pytest.approx(2.14)
    assert last["end"] == pytest.approx(case.duration)
    assert last["words"][0]["end"] == pytest.approx(case.duration)


def test_resume_cancels_while_waiting_for_lazy_model(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        task, [{"start": 0, "end": 1, "text": "saved"}], 1, "en", 0.9, None,
    )
    checkpoint = cp.checkpoint_path(task.file_path)
    saved = checkpoint.read_bytes()
    monkeypatch.setattr(tr, "MODEL_READY", False)
    monkeypatch.setattr(tr.media_audio, "audio_delay", lambda _path: 0.0)  # its ffprobe wait sleeps as well
    sleeps = []
    real_sleep, waiting = tr.time.sleep, threading.current_thread()

    def cancel_during_wait(seconds):
        if threading.current_thread() is not waiting:  # left over from another test: "time" is shared
            return real_sleep(seconds)
        assert not sleeps, "resume kept waiting after cancellation"
        sleeps.append(seconds)
        task.cancelled = True

    monkeypatch.setattr(tr.time, "sleep", cancel_during_wait)
    assert tr.resume_transcription(task)
    assert sleeps == [0.5] and checkpoint.read_bytes() == saved
    assert not task.output_paths


@pytest.mark.parametrize("clock", [float("nan"), float("inf")], ids=["nan", "inf"])
def test_nonfinite_segment_end_preserves_text_before_progress(endpoint_case, monkeypatch, clock):
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0, 0.8, "prefix"), Segment(1, clock, "bad clock"),
                               Segment(1.4, 2.0, "tail after bad clock")])
    with pytest.raises(RuntimeError, match="Recovery data:"):
        tr.transcribe(task, progress_cb=lambda _: None)
    records = [json.loads(path.read_text(encoding="utf-8"))
               for path in cp.partials_dir().glob("*.timing-recovery.json")]
    assert any([cue["text"] for cue in row["segments"]]
               == ["prefix", "bad clock", "tail after bad clock"] for row in records)
    saved = json.loads(cp.checkpoint_path(task.file_path).read_text(encoding="utf-8"))
    assert [cue["text"] for cue in saved["segments"]] == ["prefix"]


def test_start_only_clip_progress_uses_remaining_duration(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    task.clip_start = 1.0
    monkeypatch.setitem(tr.config, "diarization_enabled", False)
    install_model(monkeypatch, [Segment(0.0, 1.2)], duration=1.488)
    progress = []

    tr.transcribe(task, progress_cb=progress.append)

    assert 79 in progress  # 1.2 of 1.488 seconds, with one point reserved for export


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("tail_has_speech", [False, True])
def test_shortened_resume_slice_does_not_shorten_saved_cue(endpoint_case, monkeypatch, tail_has_speech):
    case = endpoint_case
    media = case.audio.with_suffix(".mp3")
    media.write_bytes(case.audio.read_bytes())
    case.audio = media
    task = output_task(case)
    original_pcm_duration = tr._pcm_duration
    monkeypatch.setattr(tr, "_pcm_duration", lambda path: (
        None if str(path) == task.file_path else original_pcm_duration(path)
    ))
    task._audio_end = case.duration
    tr._write_periodic_checkpoint(
        task, [{"start": 0, "end": 2.47, "text": "saved cue"}], 2.4, "en", 0.9, None,
    )
    tail = [Segment(0.01, 0.065, "new cue")] if tail_has_speech else []
    install_model(monkeypatch, tail, duration=0.05)

    assert tr.resume_transcription(task)
    cues = case.writes[-1]
    # A new cue cuts it where that one begins, not at the end of the short slice (2.45).
    assert cues[0] == {"start": 0, "end": pytest.approx(2.41 if tail_has_speech else 2.47), "text": "saved cue"}
    assert len(cues) == 1 + tail_has_speech
    if tail_has_speech:
        assert cues[1]["text"] == "new cue"
        assert cues[1]["end"] == pytest.approx(2.45)


@pytest.mark.usefixtures("tail_only_decoder")
def test_resume_progress_ignores_a_nonfinite_loop_guard_tick(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    tr._write_periodic_checkpoint(
        task, [{"start": 0, "end": 1, "text": "saved"}], 1, "en", 0.9, None,
    )
    install_model(monkeypatch, [tr._loop_guard.LoopGuardTick(float("inf")),
                               Segment(0.1, 0.5, "new")])

    assert tr.resume_transcription(task, progress_cb=lambda _: None)
    assert [cue["text"] for cue in endpoint_case.writes[-1]] == ["saved", "new"]


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize(("captured", "cursor", "second_aligned_end"), [
    (1, 5.25, 6.18),
    (2, 6.18, 6.18),
    (2, 32.25, 32.60),
])
def test_batched_overhang_keeps_cue_bounds_and_resumes_at_decode_cursor(
    endpoint_case, monkeypatch, captured, cursor, second_aligned_end,
):
    import numpy as np
    from faster_whisper.transcribe import restore_speech_timestamps
    from faster_whisper.vad import collect_chunks
    from core.speech_collect import batch_source_bounds
    from core.backends.faster_whisper_be import BatchedInferencePipeline, WhisperModel

    rate = 16000
    case = endpoint_case
    with wave.open(str(case.audio), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", ""))
        output.writeframes(b"\0\0" * (40 * rate))
    monkeypatch.setattr(tr, "get_duration", lambda path: 40.0)
    second_end = 32.25 if second_aligned_end > 32 else 32.
    speech = [{"start": 0, "end": int(5.25 * rate)}, {"start": 6 * rate, "end": int(second_end * rate)}]
    with batch_source_bounds():
        _, metadata = collect_chunks(np.zeros(40 * rate), speech, rate, max_duration=30)
    model = object.__new__(WhisperModel)
    model.frames_per_second = 100
    model.time_precision = 0.02
    model.feature_extractor = SimpleNamespace(sampling_rate=rate)

    def align(tokenizer, tokens, encoder_output, num_frames):
        assert num_frames == [600, 2700 if second_end > 32 else 2600]
        return [[dict(word=" again", tokens=[42], start=5.1, end=5.6, probability=1.)],
                [dict(word=" again", tokens=[43], start=.04, end=second_aligned_end - 6, probability=1.)]]

    model.find_alignment = align
    batch = BatchedInferencePipeline(model=model)
    batch.generate_segment_batched = lambda *args: (
        None, [dict(tokens=[token], avg_logprob=-.2, no_speech_prob=.1) for token in (42, 43)])
    tokenizer = SimpleNamespace(timestamp_begin=100, eot=99, decode=lambda tokens: "again")
    options = SimpleNamespace(word_timestamps=True, prepend_punctuations="",
                              append_punctuations="", temperatures=[0.])
    produced = batch._batched_segments_generator([None, None], tokenizer, metadata, 2, options, False)
    segments = list(restore_speech_timestamps(produced, speech, rate))
    cue_ends = [6.35, second_aligned_end]
    assert [s.end for s in segments] == cue_ends

    task = output_task(case)

    def cancel_after_prefix():
        yield from segments[:captured]
        task.cancelled = True

    install_model(monkeypatch, cancel_after_prefix(), duration=40.)
    tr.transcribe(task)
    saved = cp.load_checkpoint(str(case.audio))
    assert [s["end"] for s in saved["segments"]] == cue_ends[:captured]

    seen = []
    slice_audio = tr._slice_audio_from

    def slice_at(source, start, directory, **kwargs):
        seen.append(start)
        return slice_audio(source, start, directory, **kwargs)

    monkeypatch.setattr(tr, "_slice_audio_from", slice_at)
    paused_resume = output_task(case)

    def cancel_before_next_cue():
        paused_resume.cancelled = True
        yield from ()

    install_model(monkeypatch, cancel_before_next_cue(), duration=40. - cursor)
    assert tr.resume_transcription(paused_resume)
    saved = cp.load_checkpoint(str(case.audio))
    assert saved["last_end_time"] == pytest.approx(cursor)

    tail = [Segment(6.04 - cursor, 6.18 - cursor, "again")] if captured == 1 else []
    next_start = max(cursor, 6.18) + .04
    install_model(monkeypatch, tail + [Segment(next_start - cursor, next_start - cursor + .08, "next")],
                  duration=40. - cursor)
    assert tr.resume_transcription(output_task(case))
    assert seen == pytest.approx([cursor, cursor])
    assert [s["text"] for s in case.writes[-1]] == ["again", "again", "next"]


def test_post_alignment_cannot_reintroduce_out_of_media_end(endpoint_case, monkeypatch):
    case = endpoint_case
    task = output_task(case)
    install_model(monkeypatch, [Segment(2.14, 2.4, words=[Word(2.3, 2.4)])])

    def align(task, segments, *args):
        segments[-1]["end"] = 3.12
        segments[-1]["words"][0]["end"] = 3.12
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", align)
    tr.transcribe(task)
    assert_written_bound(case, task, 2.14, case.duration)


def test_completed_resume_checkpoint_is_bounded_before_output(endpoint_case, monkeypatch):
    case = endpoint_case
    task = output_task(case)
    segments = [{"start": 2.14, "end": 3.12, "text": "last words",
                 "words": [{"start": 2.3, "end": 3.12, "word": "last", "probability": 0.9}]}]
    tr._write_periodic_checkpoint(task, segments, 3.12, "en", 0.9, None,
                                  transcription_completed=True)
    monkeypatch.setattr(tr, "_slice_audio_from", lambda *a, **kw: pytest.fail("no decode needed"))
    assert tr.resume_transcription(task)
    assert_written_bound(case, task, 2.14, case.duration)


@pytest.mark.parametrize("duration,end", [(0.0, 3.12), (2.488, 1.4)])
def test_valid_or_unknown_duration_retains_original_times(endpoint_case, monkeypatch, duration, end):
    case = endpoint_case
    monkeypatch.setattr(tr, "get_duration", lambda path: duration)
    if duration == 0:
        # The PCM header alone is not trusted: remove the final frames so
        # neither the container estimate nor verified samples know the end.
        case.audio.write_bytes(case.audio.read_bytes()[:-32000])
    install_model(monkeypatch, [Segment(0.2, end, words=[Word(0.3, end)])], duration=duration)
    task = output_task(case)
    tr.transcribe(task)
    assert_written_bound(case, task, 0.2, end)


def test_endpoint_does_not_prove_iterator_completion(endpoint_case, monkeypatch):
    case = endpoint_case

    def segments():
        yield Segment(2.14, 3.12, words=[Word(2.3, 3.12)])
        raise RuntimeError("decoder failed after the final timestamp")

    install_model(monkeypatch, segments())
    task = output_task(case)
    with pytest.raises(RuntimeError, match="decoder failed after the final timestamp"):
        tr.transcribe(task)
    assert not case.writes
    checkpoint = cp.load_checkpoint(str(case.audio))
    assert checkpoint["segments"][0]["text"] == "last words"


@pytest.mark.parametrize("probe", [0.0, 1.0, 8.0])
def test_actual_decoder_duration_wins_over_container_estimate(endpoint_case, monkeypatch, probe):
    case = endpoint_case
    monkeypatch.setattr(tr, "get_duration", lambda path: probe)
    install_model(monkeypatch, [Segment(2.14, 3.12, words=[Word(2.3, 3.12)])],
                  duration=case.duration)
    task = output_task(case)
    tr.transcribe(task)
    assert_written_bound(case, task, 2.14, case.duration)


def test_real_vtt_writer_retains_internal_marker_after_endpoint_cap(endpoint_case, monkeypatch):
    from core.convert import parse_to_segments

    case = endpoint_case
    install_model(monkeypatch, [Segment(2.14, 3.12,
                                       words=[Word(2.24, 3.12, "last words")])], duration=case.duration)
    task = output_task(case)
    task.output_formats = ["vtt"]
    tr.transcribe(task)
    body = Path(task.output_paths[0]).read_text(encoding="utf-8")
    assert "<00:00:02.240><c>last words</c>" in body
    parsed = parse_to_segments(task.output_paths[0])
    assert len(parsed) == 1 and 2.14 < 2.24 < parsed[0]["end"] <= case.duration


@pytest.mark.parametrize("fmt", tr.supported_formats())
@pytest.mark.parametrize("duration", [2.488, 39817 / 16000, 47993 / 16000])
@pytest.mark.parametrize("near_end", [False, True])
def test_every_real_writer_keeps_serialized_timestamps_inside_audio(
    endpoint_case, monkeypatch, fmt, duration, near_end,
):
    case = endpoint_case
    with wave.open(str(case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        source.writeframes(b"\0\0" * round(duration * 16000))
    monkeypatch.setattr(tr, "get_duration", lambda path: duration)
    interval_formats = {"srt", "vtt", "ass", "tsv", "elan"}
    start = (duration - (0.018 if fmt in interval_formats else 0.00001)) if near_end else 2.14
    middle = (start + duration) / 2
    install_model(monkeypatch, [Segment(start, duration + 0.632,
                                       words=[Word(start, middle, "last"),
                                              Word(middle, duration + 0.632, " words")])], duration=duration)
    task = output_task(case)
    task.output_formats = [fmt]
    if fmt == "pdf":
        from reportlab import rl_config

        monkeypatch.setattr(rl_config, "pageCompression", 0)
    tr.transcribe(task)
    assert len(task.output_paths) == 1
    path = Path(task.output_paths[0])
    assert path.is_file() and path.stat().st_size
    assert case.writes[-1][0]["text"] == "last words"
    assert case.writes[-1][0]["end"] <= duration
    if fmt in {"json", "srt", "vtt", "ass", "tsv", "elan"}:
        from core.convert import parse_to_segments

        parsed = parse_to_segments(str(path))
        assert parsed and "last" in parsed[0]["text"]
        assert all(0 <= item["start"] < item["end"] <= duration for item in parsed)
        assert all(word["end"] <= duration for item in parsed for word in item.get("words", []))
        if fmt == "vtt":
            inline = re.findall(r"<(\d+:\d\d:\d\d\.\d+)>", path.read_text(encoding="utf-8"))
            assert inline and all(_clock_seconds(value) <= duration for value in inline)
            assert all(parsed[0]["start"] < _clock_seconds(value) < parsed[0]["end"]
                       for value in inline)
    elif fmt in {"docx", "smtv_docx"}:
        from docx import Document

        document = Document(path)
        text = "\n".join([paragraph.text for paragraph in document.paragraphs] +
                         [cell.text for table in document.tables for row in table.rows for cell in row.cells])
        assert "last words" in text
        assert all(_clock_seconds(value) <= duration for value in re.findall(r"\d+:\d\d:\d\d(?:\.\d+)?", text))
    elif fmt == "pdf":
        content = path.read_bytes()
        assert content.startswith(b"%PDF-")
        strings = re.findall(rb"\(([^()]*)\)\s*Tj", content)
        assert b"last words" in b" ".join(strings)
        assert all(_clock_seconds(clock.decode("ascii")) <= duration
                   for item in strings for clock in re.findall(rb"\d+:\d\d:\d\d", item))
    elif fmt == "otr":
        body = json.loads(path.read_text(encoding="utf-8"))
        timestamps = re.findall(r'data-timestamp="([\d.]+)"', body["text"])
        assert timestamps and all(float(value) <= duration for value in timestamps)
        assert "last words" in body["text"]
    else:
        text = path.read_text(encoding="utf-8")
        assert "last" in text
        # These formats emit starts only, so inferred import durations are
        # not an emitted media endpoint (oTranscribe assumes a five-second tail).
        clocks = re.findall(r"\d+:\d\d(?::\d\d)?(?:\.\d+)?", text)
        assert all(_clock_seconds(value) <= duration for value in clocks)


def _clock_seconds(clock):
    seconds = 0.0
    for part in clock.split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


@pytest.mark.parametrize("fmt,start", [("srt", 2.4879), ("vtt", 2.4879), ("ass", 2.479)])
def test_short_final_cue_keeps_a_representable_positive_interval(endpoint_case, monkeypatch, fmt, start):
    duration = 39817 / 16000
    with wave.open(str(endpoint_case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        source.writeframes(b"\0\0" * 39817)
    install_model(monkeypatch, [Segment(start, duration, words=[])], duration=duration)
    task = output_task(endpoint_case)
    task.output_formats = [fmt]
    tr.transcribe(task)
    from core.convert import parse_to_segments

    result = parse_to_segments(task.output_paths[0])
    assert result[0]["text"] == "last words"
    assert 0 <= result[0]["start"] < result[0]["end"] <= duration


@pytest.mark.parametrize("kind", ["segment", "word", "unrepresentable"])
def test_unusable_timing_keeps_all_decoded_text_before_error(endpoint_case, monkeypatch, kind):
    case = endpoint_case
    invalid = (Segment(2.6, 3.12, words=[Word(2.7, 3.12)]) if kind == "segment" else
               Segment(2.14, 3.12, words=[Word(2.6, 3.22)]) if kind == "word" else
               Segment(2.4884, 39817 / 16000, words=[]))
    duration = 39817 / 16000 if kind == "unrepresentable" else case.duration
    if kind == "unrepresentable":
        with wave.open(str(case.audio), "wb") as source:
            source.setnchannels(1)
            source.setsampwidth(2)
            source.setframerate(16000)
            source.writeframes(b"\0\0" * 39817)
    install_model(monkeypatch, [invalid], duration=duration)
    task = output_task(case)
    task.output_formats = ["srt"]
    tr.transcribe(task)
    assert task.output_paths and all(Path(p).is_file() for p in task.output_paths)
    assert all("last words" not in Path(p).read_text(encoding="utf-8") for p in task.output_paths)
    saved = []
    for path in cp.partials_dir().rglob("*"):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeError, ValueError):
            continue
        saved.extend(data.get("segments", []))
    assert any(item.get("text") == "last words" for item in saved)
    if kind == "word":
        assert any(any(word.get("word") == "last" for word in item.get("words", [])) for item in saved)
    assert task.output_paths


def test_long_pcm_input_bounds_the_last_cue_and_checkpoint(endpoint_case, monkeypatch):
    case = endpoint_case
    with wave.open(str(case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        for _ in range(2619):
            source.writeframesraw(b"\0\0" * 16000)
        source.writeframesraw(b"\0\0" * 7808)
    with wave.open(str(case.audio), "rb") as source:
        duration = source.getnframes() / source.getframerate()
    assert duration == 2619.488
    monkeypatch.setattr(tr, "get_duration", lambda path: duration)
    install_model(monkeypatch, [Segment(0, 0.5, "first", []),
                               Segment(2590.14, 2620.12, words=[Word(2600.2, 2620.12)])],
                  duration=duration)
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 1)
    captured = []
    checkpoint = tr._write_periodic_checkpoint

    def record(task, segments, cursor, *args, **kwargs):
        captured.append((deepcopy(segments), cursor))
        return checkpoint(task, segments, cursor, *args, **kwargs)

    monkeypatch.setattr(tr, "_write_periodic_checkpoint", record)
    task = output_task(case)
    tr.transcribe(task)
    assert [item["text"] for item in case.writes[-1]] == ["first", "last words"]
    assert case.writes[-1][-1]["end"] == pytest.approx(duration)
    assert all(segments[-1]["end"] <= duration and cursor <= duration for segments, cursor in captured)


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, "2.488", True, 9999])
def test_invalid_saved_audio_bound_keeps_original_checkpoint(endpoint_case, monkeypatch, invalid):
    case = endpoint_case
    task = output_task(case)
    prior = [{"start": 0, "end": 1, "text": "saved text", "words": []}]
    tr._write_periodic_checkpoint(task, prior, 1, "en", 0.9, None,
                                  transcription_completed=True)
    path = cp.checkpoint_path(str(case.audio))
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["audio_end"] = invalid
    original = json.dumps(payload).encode("utf-8")
    path.write_bytes(original)
    assert tr.resume_transcription(task) is False
    assert not case.writes
    assert any(item.is_file() and item.read_bytes() == original for item in path.parent.rglob("*"))


def test_invalid_clip_saves_raw_words_without_replacing_whole_file_checkpoint(endpoint_case, monkeypatch):
    case = endpoint_case
    whole = output_task(case)
    tr._write_periodic_checkpoint(whole, [{"start": 0, "end": 0.5, "text": "old whole-file text"}],
                                  0.5, "en", 0.9, None)
    path = cp.checkpoint_path(str(case.audio))
    old_bytes = path.read_bytes()
    original = Segment(1.1, 1.5, words=[Word(1.2, 1.5)])
    install_model(monkeypatch, [original], duration=0.988)
    task = output_task(case)
    task.clip_start, task.clip_end = 0.5, 1.488
    tr.transcribe(task)
    assert task.output_paths and all("last words" not in Path(p).read_text(encoding="utf-8") for p in task.output_paths)
    assert path.read_bytes() == old_bytes
    assert original.words[0] == Word(1.2, 1.5)
    raw = [json.loads(item.read_text(encoding="utf-8"))
           for item in path.parent.glob("*.timing-recovery.json")]
    assert raw[-1]["segments"][0]["text"] == "last words"
    assert raw[-1]["segments"][0]["words"][0]["word"] == "last"
    assert raw[-1]["segments"][0]["end"] == 2.0


def test_completed_checkpoint_reuses_saved_sample_end_without_container_guess(endpoint_case, monkeypatch):
    case = endpoint_case
    task = output_task(case)
    task._audio_end = case.duration
    segments = [{"start": 2.14, "end": 3.12, "text": "last words",
                 "words": [{"start": 2.3, "end": 3.12, "word": "last", "probability": 0.9}]}]
    tr._write_periodic_checkpoint(task, segments, 3.12, "en", 0.9, None,
                                  transcription_completed=True)
    monkeypatch.setattr(tr, "get_duration", lambda path: 0.1)
    assert tr.resume_transcription(output_task(case))
    assert case.writes[-1][0]["end"] == pytest.approx(case.duration)


@pytest.mark.parametrize("fmt", ["srt", "vtt", "ass"])
@pytest.mark.parametrize("case_name", ["tiny-segment", "zero-segment", "zero-word"])
def test_existing_small_timing_repairs_stay_compatible_away_from_eof(
    endpoint_case, monkeypatch, fmt, case_name,
):
    from core.writers import get_writer

    if case_name == "tiny-segment":
        decoded = Segment(0.2001, 0.2002, words=[])
    elif case_name == "zero-segment":
        decoded = Segment(0.2, 0.2, words=[])
    else:
        decoded = Segment(0.2, 1.0, words=[Word(0.5, 0.5)])
    expected = get_writer(fmt)([tr._segment_to_dict(decoded, True)], str(endpoint_case.audio))
    install_model(monkeypatch, [decoded])
    task = output_task(endpoint_case)
    task.output_formats = [fmt]
    tr.transcribe(task)
    assert Path(task.output_paths[0]).read_text(encoding="utf-8") == expected


def test_rejected_later_segment_preserves_the_entire_original_record(endpoint_case):
    task = output_task(endpoint_case)
    task._audio_end = 2.0
    raw = [{"start": 0, "end": 3, "text": "first raw words", "words": []},
           {"start": 3, "end": 4, "text": "second raw words", "words": []}]
    original = deepcopy(raw)
    tr._enforce_audio_end(task, raw)
    assert raw == [dict(original[0], end=2.0)]
    records = [json.loads(path.read_text(encoding="utf-8"))
               for path in cp.partials_dir().glob("*.timing-recovery.json")]
    assert records[-1]["segments"] == original


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("late_start,late_end", [(602.82, 604.48), (600.96, 601.96)])
def test_native_late_cue_does_not_poison_valid_checkpoint(
    endpoint_case, monkeypatch, resume, late_start, late_end,
):
    """Real decoder clocks reproduced with synthetic text and a 600 s PCM extent."""
    case = endpoint_case
    with wave.open(str(case.audio), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * (600 * 16000))
    monkeypatch.setattr(tr, "get_duration", lambda path: 600.0)
    # No periodic write: the exception handler must preserve even the newest
    # valid segment, rather than relying on an older checkpoint's existence.
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 10000)
    monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SECONDS", float("inf"))
    task = output_task(case)
    offset = 1.0 if resume else 0.0
    if resume:
        tr._write_periodic_checkpoint(task, [{"start": 0, "end": 1, "text": "prior"}],
                                      1, "en", 0.9, None)
    install_model(monkeypatch, [Segment(598.0 - offset, 599.0 - offset, "valid tail", []),
                               Segment(late_start - offset, late_end - offset,
                                       "unplaced text", [Word(late_start - offset, late_end - offset)])],
                  duration=600.0 - offset)
    run = tr.resume_transcription if resume else tr.transcribe
    run(task)
    assert len(task.output_paths) == 3
    assert [s["text"] for s in case.writes[-1]] == (["prior", "valid tail"] if resume else ["valid tail"])
    assert all("unplaced text" not in Path(p).read_text(encoding="utf-8") for p in task.output_paths)
    assert not cp.checkpoint_path(str(case.audio)).exists()
    recovery = [json.loads(path.read_text(encoding="utf-8"))
                for path in cp.partials_dir().glob("*.timing-recovery.json")]
    assert recovery[-1]["segments"][-1]["text"] == "unplaced text"
    assert recovery[-1]["segments"][-1]["start"] == late_start
    assert recovery[-1]["segments"][-1]["end"] == late_end
    assert recovery[-1]["segments"][-1]["words"][0]["start"] == late_start
    assert recovery[-1]["segments"][-1]["words"][0]["end"] == late_end


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
def test_bad_word_does_not_replace_valid_checkpoint(endpoint_case, monkeypatch, resume):
    case = endpoint_case
    task = output_task(case)
    offset = 1.0 if resume else 0.0
    if resume:
        tr._write_periodic_checkpoint(task, [{"start": 0, "end": 1, "text": "prior"}],
                                      1, "en", 0.9, None)
    install_model(monkeypatch, [Segment(1.1 - offset, 1.5 - offset, "valid", []),
                               Segment(2.0 - offset, 2.3 - offset, "bad word",
                                       [Word(2.6 - offset, 2.5 - offset)])],
                  duration=case.duration - offset)
    with pytest.raises(RuntimeError, match="Decoded timing is outside"):
        (tr.resume_transcription if resume else tr.transcribe)(task)
    checkpoint = json.loads(cp.checkpoint_path(str(case.audio)).read_text(encoding="utf-8"))
    assert checkpoint["last_end_time"] == 1.5
    assert checkpoint["segments"][-1]["text"] == "valid"


def test_rejected_rescue_keeps_first_pass_checkpoint(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0.2, 1.5, "first pass", [])])
    monkeypatch.setattr(tr, "_rescue_collapsed", lambda task, data, *a, **kw: data + [
        {"start": 2.6, "end": 3.0, "text": "unplaced rescue", "words": []}])
    tr.transcribe(task)
    assert len(task.output_paths) == 3
    assert endpoint_case.writes[-1][0]["text"] == "first pass"
    assert all("unplaced rescue" not in Path(p).read_text(encoding="utf-8") for p in task.output_paths)
    recovery = [json.loads(path.read_text(encoding="utf-8"))
                for path in cp.partials_dir().glob("*.timing-recovery.json")]
    assert recovery[-1]["segments"][-1:] == [
        {"start": 2.6, "end": 3.0, "text": "unplaced rescue", "words": []}]


@pytest.mark.usefixtures("tail_only_decoder")
def test_rejected_first_resume_cue_keeps_previous_checkpoint_bytes(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    tr._write_periodic_checkpoint(task, [{"start": 0, "end": 1, "text": "prior"}],
                                  1, "en", 0.9, None)
    path = cp.checkpoint_path(str(endpoint_case.audio))
    previous = path.read_bytes()
    install_model(monkeypatch, [Segment(1.6, 2.0, "unplaced", [])],
                  duration=endpoint_case.duration - 1.0)
    assert tr.resume_transcription(task)
    assert not path.exists() and len(task.output_paths) == 3
    assert endpoint_case.writes[-1] == [{"start": 0, "end": 1, "text": "prior"}]
    records = list(cp.partials_dir().glob("*.timing-recovery.json"))
    assert json.loads(records[-1].read_text(encoding="utf-8"))["segments"][-1]["text"] == "unplaced"


def test_recovery_write_failure_keeps_valid_prefix_checkpoint(endpoint_case, monkeypatch):
    install_model(monkeypatch, [Segment(0.2, 1.5, "valid", []),
                               Segment(2.6, 3.0, "unplaced", [])])

    def disk_error(*args):
        raise OSError("recovery storage unavailable")

    monkeypatch.setattr(tr, "_keep_timing_recovery", disk_error)
    with pytest.raises(OSError, match="recovery storage unavailable"):
        tr.transcribe(output_task(endpoint_case))
    checkpoint = json.loads(cp.checkpoint_path(str(endpoint_case.audio)).read_text(encoding="utf-8"))
    assert checkpoint["last_end_time"] == 1.5
    assert checkpoint["segments"][0]["text"] == "valid"


def test_resampler_rounding_does_not_extend_the_original_pcm(endpoint_case, monkeypatch):
    from faster_whisper.audio import decode_audio

    case = endpoint_case
    with wave.open(str(case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(44100)
        source.writeframes(b"\0\0" * 109747)
    source_end = 109747 / 44100
    decoded_end = len(decode_audio(str(case.audio))) / 16000
    assert decoded_end > source_end
    monkeypatch.setattr(tr, "get_duration", lambda path: 8.0)
    install_model(monkeypatch, [Segment(2.14, 3.12, words=[Word(2.3, 3.12)])],
                  duration=decoded_end)
    task = output_task(case)
    tr.transcribe(task)
    assert case.writes[-1][0]["end"] <= source_end + 1e-9


@pytest.mark.parametrize("duration", [2.488, 39817 / 16000])
def test_cloud_failure_partial_srt_uses_the_same_audio_endpoint(endpoint_case, monkeypatch, duration):
    from core.backends.base import PartialResultError
    from core.convert import parse_to_segments

    case = endpoint_case
    with wave.open(str(case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        source.writeframes(b"\0\0" * round(duration * 16000))
    error = PartialResultError("original provider failure", [{"start": 2.14, "end": 3.12,
                                                              "text": "paid words", "words": []}])

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            raise error

    with pytest.raises(PartialResultError) as caught:
        tr._transcribe_via_alt_backend("test", output_task(case), None, None, None, backend=Backend())
    assert caught.value is error
    parsed = parse_to_segments(str(case.audio.with_suffix(".partial.srt")))
    assert parsed[0]["text"] == "paid words"
    assert parsed[0]["end"] <= duration


def test_invalid_paid_partial_keeps_original_error_and_previous_file(endpoint_case):
    from core.backends.base import PartialResultError

    case = endpoint_case
    partial = case.audio.with_suffix(".partial.srt")
    partial.write_text("previous partial sentinel", encoding="utf-8")
    old = partial.read_bytes()
    segments = [{"start": 2.6, "end": 2.5, "text": "paid words",
                 "words": [{"start": 2.7, "end": 3.12, "word": "paid", "probability": 0.9}]}]
    error = PartialResultError("original provider failure", segments)

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            raise error

    with pytest.raises(PartialResultError) as caught:
        tr._transcribe_via_alt_backend("test", output_task(case), None, None, None, backend=Backend())
    assert caught.value is error and partial.read_bytes() == old
    records = [json.loads(path.read_text(encoding="utf-8"))
               for path in cp.partials_dir().glob("*.timing-recovery.json")]
    assert records[-1]["segments"] == segments


@pytest.mark.parametrize("chapter_start", [0.0, 2.6])
def test_chapter_sidecar_never_exports_an_out_of_audio_extent(endpoint_case, monkeypatch, chapter_start):
    case = endpoint_case
    install_model(monkeypatch, [Segment(2.14, 2.4, words=[Word(2.3, 2.4)])])
    monkeypatch.setattr(tr, "_write_chapter_sidecar", case.chapter_writer)

    def post(task, segments, *args):
        task._chapters_for_writer = [{"start": chapter_start, "end": 3.12, "title": "kept chapter"}]
        return 0

    monkeypatch.setattr(tr, "_run_post_pipeline", post)
    task = output_task(case)
    tr.transcribe(task)
    sidecars = [path for path in task.output_paths if path.endswith(".chapters.json")]
    if chapter_start == 0:
        assert len(sidecars) == 1
        chapters = json.loads(Path(sidecars[0]).read_text(encoding="utf-8"))
        assert chapters[0]["title"] == "kept chapter" and chapters[0]["end"] <= case.duration
    else:
        assert not sidecars
        records = [json.loads(path.read_text(encoding="utf-8"))
                   for path in cp.partials_dir().glob("*.timing-recovery.json")]
        assert records[-1]["segments"][0]["title"] == "kept chapter"


def test_derived_audio_cannot_extend_original_pcm_media(endpoint_case, monkeypatch, tmp_path):
    case = endpoint_case
    derived = tmp_path / "derived.wav"
    with wave.open(str(derived), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        source.writeframes(b"\0\0" * 48000)
    monkeypatch.setattr(tr, "_maybe_denoise", lambda *a, **kw: (str(derived), ""))
    install_model(monkeypatch, [Segment(2.14, 3.12, words=[Word(2.3, 3.12)])], duration=3.0)
    task = output_task(case)
    tr.transcribe(task)
    assert case.writes[-1][0]["end"] == pytest.approx(case.duration)


@pytest.mark.parametrize("outside", [False, True])
def test_alternative_backend_cancel_bounds_checkpoint_or_preserves_raw(endpoint_case, outside):
    from core.backends.base import LanguageInfo

    case = endpoint_case
    task = output_task(case)
    start = 2.6 if outside else 2.14
    segments = [{"start": start, "end": 3.12, "text": "cancelled words",
                 "words": [{"start": start + 0.1, "end": 3.12,
                            "word": "cancelled", "probability": 0.9}]}]
    original = deepcopy(segments)

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            task.cancelled = True
            return segments, LanguageInfo("en", 0.9)

    if outside:
        tr._transcribe_via_alt_backend("test", task, None, None, None, backend=Backend())
        assert not cp.checkpoint_path(str(case.audio)).exists()
        records = [json.loads(path.read_text(encoding="utf-8"))
                   for path in cp.partials_dir().glob("*.timing-recovery.json")]
        assert records[-1]["segments"] == original
    else:
        tr._transcribe_via_alt_backend("test", task, None, None, None, backend=Backend())
        checkpoint = cp.load_checkpoint(str(case.audio))
        assert checkpoint["segments"][0]["text"] == "cancelled words"
        assert checkpoint["segments"][0]["end"] <= case.duration
        assert checkpoint["segments"][0]["words"][0]["end"] <= case.duration
        assert checkpoint["last_end_time"] <= case.duration
    assert not case.writes


def test_otranscribe_numeric_timestamp_rounding_stays_inside_audio(endpoint_case, monkeypatch):
    case = endpoint_case
    duration = 39817 / 16000
    with wave.open(str(case.audio), "wb") as source:
        source.setnchannels(1)
        source.setsampwidth(2)
        source.setframerate(16000)
        source.writeframes(b"\0\0" * 39817)
    install_model(monkeypatch, [Segment(2.48855, duration, "late word", [])], duration=duration)
    task = output_task(case)
    task.output_formats = ["otr"]
    tr.transcribe(task)
    body = json.loads(Path(task.output_paths[0]).read_text(encoding="utf-8"))
    timestamps = re.findall(r'data-timestamp="([\d.]+)"', body["text"])
    assert timestamps and all(float(value) <= duration for value in timestamps)
    assert "late word" in body["text"]


@pytest.mark.parametrize("bound", ["missing", None, 2.488])
def test_partial_save_accepts_legacy_task_without_optional_bound(tmp_path, monkeypatch, bound):
    from core import convert

    task = SimpleNamespace(file_path=str(tmp_path / "legacy.mp3"))
    if bound != "missing":
        task._audio_end = bound
    segments = [{"start": 2.14, "end": 3.12, "text": "paid completed words"}]
    events = []
    flush, install = cp._flush_to_disk, convert._install_new_output

    def observed_flush(stream):
        flush(stream)
        events.append("durable")

    def observed_install(source, target, **kwargs):
        assert events == ["durable"]
        moved = install(source, target, **kwargs)
        events.append("published")
        return moved

    monkeypatch.setattr(cp, "_flush_to_disk", observed_flush)
    monkeypatch.setattr(convert, "_install_new_output", observed_install)
    tr._save_partial_subtitles(task, segments, None)
    output = (tmp_path / "legacy.partial.srt").read_text(encoding="utf-8")
    assert "paid completed words" in output
    assert events == ["durable", "published"]
    assert segments[0]["end"] == (2.488 if bound == 2.488 else 3.12)


def test_legacy_task_checkpoint_without_optional_bound_retains_text(endpoint_case):
    task = output_task(endpoint_case)
    del task._audio_end
    segments = [{"start": 0.2, "end": 3.12, "text": "saved legacy words"}]
    tr._write_periodic_checkpoint(task, segments, 3.12, "en", 0.9, None)
    saved = cp.load_checkpoint(task.file_path)
    assert saved is not None
    assert saved["segments"] == segments
    assert "audio_end" not in saved


@pytest.mark.parametrize("change", [
    {"device": "cpu"}, {"compute_type": "int8"}, {"batch_size": 1},
    {"device": "cpu", "compute_type": "int8", "batch_size": 1},
])
def test_completed_gpu_checkpoint_exports_after_settings_change_without_decode(endpoint_case, monkeypatch, change):
    case = endpoint_case
    tr.config.update(device="cuda", compute_type="float16", batch_size=8)
    task = output_task(case)
    tr._remember_audio_end(task, str(case.audio))
    segments = [{"start": 0.2, "end": 2.4, "text": "saved tail", "words": []}]
    tr._write_periodic_checkpoint(task, segments, 2.4, "en", 0.9, None,
                                  transcription_completed=True)
    saved = cp.load_checkpoint(str(case.audio))
    assert saved and saved["transcription_completed"] is True
    tr.config.update(change)

    def refuse(*_a, **_k):
        raise AssertionError("A complete checkpoint must not slice or decode audio again")

    monkeypatch.setattr(tr, "_slice_audio_from", refuse)
    monkeypatch.setattr(tr, "_whisper_runner", refuse)
    resumed = output_task(case)
    assert tr.resume_transcription(resumed) is True
    assert len(resumed.output_paths) == 3
    assert case.writes[-1] == segments
    for name in resumed.output_paths:
        assert "saved tail" in Path(name).read_text(encoding="utf-8")
    assert not cp.checkpoint_path(str(case.audio)).exists()


@pytest.mark.parametrize("backend,model", [("nvidia_asr", "parakeet"), ("faster_whisper", "large-v3-turbo")])
def test_completed_translation_exports_with_current_incompatible_decoder(endpoint_case, monkeypatch, backend, model):
    case = endpoint_case
    tr.config.update(model={"name": "small"}, whisper_model="small", transcribe_backend="faster_whisper")
    task = output_task(case)
    task.whisper_task = "translate"
    tr._remember_audio_end(task, str(case.audio))
    segments = [{"start": 0.2, "end": 2.4, "text": "saved English translation", "words": []}]
    tr._write_periodic_checkpoint(task, segments, 2.4, "fa", 0.9, None,
                                  transcription_completed=True)
    tr.config.update(model={"name": model}, whisper_model=model, transcribe_backend=backend)

    def refuse(*_a, **_k):
        raise AssertionError("A completed translation must not decode or slice again")

    monkeypatch.setattr(tr, "_slice_audio_from", refuse)
    monkeypatch.setattr(tr, "_whisper_runner", refuse)
    resumed = output_task(case)
    assert tr.resume_transcription(resumed) is True
    assert resumed.whisper_task == "translate"
    assert case.writes[-1] == segments
    assert len(resumed.output_paths) == 3
    assert all(".en-translated." in Path(path).name for path in resumed.output_paths)
    assert all("saved English translation" in Path(path).read_text(encoding="utf-8")
               for path in resumed.output_paths)


@pytest.mark.parametrize("phase", ["post", "write"])
def test_changed_settings_completed_checkpoint_survives_post_or_output_failure(endpoint_case, monkeypatch, phase):
    case = endpoint_case
    task = output_task(case)
    tr.config.update(device="cuda", compute_type="float16")
    tr._remember_audio_end(task, str(case.audio))
    segments = [{"start": 0.2, "end": 2.4, "text": "irreplaceable text", "words": []}]
    tr._write_periodic_checkpoint(task, segments, 2.4, "en", 0.9, None,
                                  transcription_completed=True)
    path = cp.checkpoint_path(str(case.audio))
    original = path.read_bytes()
    tr.config.update(device="cpu", compute_type="int8")

    def fail(*_a, **_k):
        raise OSError("synthetic post/output failure")

    monkeypatch.setattr(tr, "_run_post_pipeline" if phase == "post" else "_write_outputs", fail)
    with pytest.raises(OSError, match="synthetic post/output failure"):
        tr.resume_transcription(output_task(case))
    assert path.read_bytes() == original

@pytest.mark.parametrize("mode", ["clip", "full", "error", "server", "normal"])
def test_interrupted_prefix(endpoint_case, monkeypatch, mode):
    task = output_task(endpoint_case)
    if mode == "clip":
        task.clip_end = 0.9
    if mode == "server":
        monkeypatch.setattr(type(task), "is_server", True, raising=False)
    if mode in ("full", "error"):
        def full(*args, **kwargs):
            raise OSError(28, "No space left")
        monkeypatch.setattr(cp, "write_checkpoint", full)
        monkeypatch.setattr(tr, "_CHECKPOINT_EVERY_N_SEGMENTS", 1)

    def decode():
        yield Segment(0, 0.32, "the first line")
        yield Segment(0.4, 0.82, "می‌شود 中文")
        if mode == "error":
            raise RuntimeError("decoder stopped")
        task.cancelled = True

    previous = endpoint_case.audio.with_suffix(".partial.srt")
    previous.write_bytes(b"earlier")
    install_model(monkeypatch, decode())
    lines = []
    with pytest.raises(RuntimeError, match="decoder stopped") if mode == "error" else nullcontext():
        tr.transcribe(task, log_cb=lines.append)
    assert previous.read_bytes() == b"earlier"
    if mode == "normal":
        assert cp.has_checkpoint(task.file_path) and not task.output_paths
        return
    assert task.output_paths and len(task.output_paths) == 1
    kept = Path(task.output_paths[0])
    assert ".partial" in kept.name and str(kept) in "\n".join(lines)
    data = kept.read_text(encoding="utf-8")
    assert "the first line" in data and "می‌شود 中文" in data
    if mode == "clip":
        assert not cp.has_checkpoint(task.file_path)


@pytest.mark.parametrize("mode", ["alternative", "resume"])
def test_interrupted_other_decoders(endpoint_case, monkeypatch, mode, tail_only_decoder):
    from core.backends.base import LanguageInfo

    task = output_task(endpoint_case)

    def full(*args, **kwargs):
        raise OSError(28, "No space left")

    if mode == "alternative":
        class Backend:
            def transcribe_to_segments(self, *args, **kwargs):
                task.cancelled = True
                return [dict(start=0., end=.3, text="new text")], LanguageInfo("en", .9)

        monkeypatch.setattr(cp, "write_checkpoint", full)
        tr._transcribe_via_alt_backend("test", task, None, None, None, backend=Backend())
    else:
        first = output_task(endpoint_case)

        def decode(current, text):
            yield Segment(.04, .3, text)
            current.cancelled = True

        install_model(monkeypatch, decode(first, "old text"))
        tr.transcribe(first)
        monkeypatch.setattr(cp, "write_checkpoint", full)
        install_model(monkeypatch, decode(task, "new text"), duration=2.188)
        assert tr.resume_transcription(task)
    assert task.output_paths
    text = Path(task.output_paths[0]).read_text(encoding="utf-8")
    assert "new text" in text
    if mode == "resume":
        assert "old text" in text


def test_read_only_clip_reports_profile_recovery(endpoint_case, monkeypatch):
    from core import convert

    task = output_task(endpoint_case)
    task.clip_end = .9
    notified = []
    task.kept_text_cb = notified.append
    original = convert._publish_new_output

    def deny(path, payload):
        if Path(path).parent == endpoint_case.audio.parent:
            raise PermissionError("read-only folder")
        return original(path, payload)

    def decode():
        yield Segment(.1, .6, "中文 می‌شود")
        task.cancelled = True

    monkeypatch.setattr(convert, "_publish_new_output", deny)
    install_model(monkeypatch, decode())
    tr.transcribe(task)
    assert not task.output_paths
    saved, = notified
    assert json.loads(Path(saved).read_bytes())["segments"][0]["text"] == "中文 می‌شود"


@pytest.mark.parametrize("code", [5, 32, 33])
@pytest.mark.parametrize("hold", [0.2, 2, 20])
def test_busy_padding_record(endpoint_case, monkeypatch, code, hold):
    import os
    import time
    from contextlib import ExitStack

    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(.1, 1, "می‌نویسم", []), Segment(1.1, 1.5, "中文", []),
                                Segment(2.99, 3.48, "padding", [])])
    replace = os.replace
    attempts = []
    with ExitStack() as stack:
        def busy(src, dst):
            if str(dst).endswith(".timing-recovery.json"):
                attempts.append(time.monotonic())
                if attempts[-1] - attempts[0] < hold:
                    if code == 32 and os.name == "nt":
                        if len(attempts) == 1:
                            stack.enter_context(open(src, "rb"))
                        with pytest.raises(OSError) as caught:
                            replace(src, dst)
                        assert caught.value.winerror == 32
                        raise caught.value
                    error = PermissionError("busy")
                    error.winerror = code
                    raise error
                stack.close()
            return replace(src, dst)

        monkeypatch.setattr(os, "replace", busy)
        tr.transcribe(task)
    assert len(attempts) > 1 and attempts[-1] - attempts[0] < 1.8
    assert bool(list(cp.partials_dir().glob("*.timing-recovery.json"))) == (hold < 1)
    if hold > 1:
        raw, = cp.partials_dir().glob("timing-*.tmp")
        assert json.loads(raw.read_text(encoding="utf-8"))["segments"][-1]["text"] == "padding"
    text = next(Path(p) for p in task.output_paths if p.endswith(".txt")).read_text(encoding="utf-8")
    assert "می‌نویسم" in text and "中文" in text and "padding" not in text


@pytest.mark.parametrize("damage", ["missing", "truncated", "rewritten"])
def test_lost_timing_record_is_not_reported_as_saved(tmp_path, monkeypatch, damage):
    import os

    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(cp, "_REPLACE_RETRY_SECONDS", 0)

    def lost(src, dst):
        if damage == "missing":
            Path(src).unlink()
            raise FileNotFoundError(src)
        if damage == "rewritten":
            Path(src).write_bytes(b"x" * Path(src).stat().st_size)
            os.utime(src, (1000000000, 1000000000))
        else:
            Path(src).write_bytes(b"truncated")
        raise PermissionError(src)

    monkeypatch.setattr(os, "replace", lost)
    with pytest.raises(OSError):
        tr._keep_timing_recovery("input.wav", [{"text": "中文"}], "test")
