"""A resumed run reads skipped speech again in the whole transcript, like a run that was not stopped."""
from __future__ import annotations

import hashlib
import os
import types

import pytest

from core import _checkpoint as cp, transcriber as tr
from core.paths import AudioInputChanged
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)

SAVED = [{"start": 0.0, "end": 4.0, "text": "before the gap"}, {"start": 40.0, "end": 50.0, "text": "after it"}]
FOUND = {"start": 5.0, "end": 9.0, "text": "speech that was skipped"}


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
    monkeypatch.setattr("core.collapse_rescue.find_suspect_spans", lambda segments, duration: [])
    monkeypatch.setattr(tr, "_maybe_denoise", lambda path, **kw: run.seen.append(path) or (path, ""))
    assert run.resume(lambda *a, **kw: pytest.fail("nothing to read again"))
    assert len(run.seen) == 1  # the tail
    assert _texts(run.case.writes[-1]) == ["before the gap", "after it", "the rest"]


@pytest.mark.parametrize("replaced", ["the prepared sound", "the recording"])
def test_the_second_reading_hears_the_prepared_sound(run, monkeypatch, tmp_path, replaced):
    prepared = tmp_path / "prepared.wav"
    prepared.write_bytes(b"clean")
    run.task.vocal_render = "music-parts-2:" + hashlib.sha256(b"clean").hexdigest()
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kw: str(prepared)
                        if path == run.task.file_path else path)

    def rescue(task, segments, audio_path, *a, **kw):
        run.seen.append(audio_path)
        kw["check_input"]()
        if replaced == "the recording":
            os.utime(task.file_path, (1, 1))
        else:
            prepared.write_bytes(b"another recording")
        with pytest.raises(AudioInputChanged):
            kw["check_input"]()
        return segments

    assert run.resume(rescue)
    assert run.seen == [str(prepared)]


def test_a_replaced_recording_is_not_read(run):
    def rescue(task, segments, *a, **kw):
        os.utime(task.file_path, (1, 1))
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
    run.task.vocal_render = "music-parts-2:" + "0" * 64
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


@pytest.mark.parametrize("mode", ["raw", "match", "different", "missing", "legacy", "full_stem"])
def test_resume_uses_the_actual_full_render(run, monkeypatch, tmp_path, mode):
    monkeypatch.setitem(tr.config, "demucs_enabled", True)
    stem = tmp_path / "音声.wav"
    stem.write_bytes(b"full" if mode in ("match", "full_stem") else b"different")
    expected = "music-parts-2:" + hashlib.sha256(b"full").hexdigest()
    previous = expected.replace("music-parts-2", "speech-clock-1")
    run.task.vocal_render = {"raw": "raw", "legacy": "", "full_stem": previous}.get(mode, expected)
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
        if mode == "full_stem":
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
    run.task.vocal_render = "music-parts-2:" + hashlib.sha256(b"full").hexdigest()
    tr._write_periodic_checkpoint(run.task, SAVED, 50.0, "en", 0.99, None)
    monkeypatch.setattr("core.separator.separate_vocals", lambda path, **kwargs: str(stem))
    monkeypatch.setattr(tr.media_audio, "audio_delay", lambda path: 3.0)
    monkeypatch.setattr(tr.media_audio, "prepare_audio_track", lambda *a: (_ for _ in ()).throw(OSError()))
    assert run.resume(lambda task, segments, *a, **kw: segments)
    assert run.case.writes[-1][0]["start"] == 0
    assert run.case.writes[-1][-1]["start"] == 50
