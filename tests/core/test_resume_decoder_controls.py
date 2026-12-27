"""Control requests must reach the decoder before overlap buffering can read ahead."""
import gc
import sys
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import _checkpoint, transcriber
from core.transcriber import _rescue_collapsed as real_rescue
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case, output_task  # noqa: F401


@pytest.mark.parametrize("text", ["word", "می‌روم", "刻"])
@pytest.mark.parametrize("action", ["pause", "cancel", "cancel-while-paused", "continue"])
def test_control_during_overlap_stops_the_next_pull(endpoint_case, monkeypatch, text, action):
    task = output_task(endpoint_case)
    monkeypatch.setitem(transcriber.config, "word_timestamps", False)
    saved = [dict(start=i / 10, end=(i + 1) / 10, text=f"{text}{i}") for i in range(9)]
    transcriber._write_periodic_checkpoint(task, saved, 0.9, "en", 0.9, None)
    baseline = _checkpoint.load_checkpoint(task.file_path)
    assert baseline and baseline["segments"] == saved
    pulls = []
    closed = []
    pauses = []

    def decoder():
        try:
            for i in range(22):
                pulls.append((i, task.cancelled, task.paused))
                if i == 0:
                    if action == "cancel":
                        task.cancelled = True
                    elif action != "continue":
                        task.paused = True
                yield Segment(i / 10, (i + 1) / 10, f"{text}{i}")
        finally:
            closed.append(len(pulls))

    def acknowledge(paused):
        if paused:
            pauses.append(len(pulls))
            if action == "cancel-while-paused":
                task.cancelled = True
            task.paused = False

    def transcribe(path, **kwargs):
        return decoder(), SimpleNamespace(language="en", language_probability=.9,
                                          duration=endpoint_case.duration, duration_after_vad=2.2)

    monkeypatch.setattr(transcriber, "set_job_paused", acknowledge)
    monkeypatch.setattr(transcriber, "MODEL", SimpleNamespace(transcribe=transcribe))
    assert transcriber.resume_transcription(task)
    assert pulls and not any(cancelled or paused for _, cancelled, paused in pulls)
    assert pauses == ([1] if action in ("pause", "cancel-while-paused") else [])
    if action.startswith("cancel"):
        assert closed == [1]
        assert _checkpoint.load_checkpoint(task.file_path) == baseline
        assert not endpoint_case.writes
    else:
        assert closed == [22]
        assert [cue["text"] for cue in endpoint_case.writes[-1]] == [f"{text}{i}" for i in range(22)]


def test_resume_thread_exhaustion_keeps_progress(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    saved = [dict(start=0., end=0.9, text="می‌روم")]
    transcriber._write_periodic_checkpoint(task, saved, 0.9, "fa", 0.9, None)

    def exhausted(*args):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(transcriber, "MODEL", object())
    monkeypatch.setattr(transcriber, "_slice_audio_from", exhausted)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        transcriber.resume_transcription(task)
    assert _checkpoint.load_checkpoint(task.file_path)["segments"] == saved


def test_failed_iterator_is_released_before_gpu_recovery():
    from core.backends.faster_whisper_be import WhisperDecode

    attempts, closed = [], []

    class Failed:
        def __iter__(self):
            return self

        def __next__(self):
            raise RuntimeError("CUDA failed with error out of memory")

        def close(self):
            closed.append(1)

    def run(audio, **kwargs):
        if attempts:
            return iter([Segment(0, 1, "ضبط")]), SimpleNamespace(language="fa")
        iterator = Failed()
        attempts.append(weakref.ref(iterator))
        return iterator, SimpleNamespace(language="fa")

    def recover(options, oom):
        assert oom and closed == [1]
        gc.collect()
        assert attempts[0]() is None

    decoder = WhisperDecode(lambda _: SimpleNamespace(transcribe=run), lambda: True, recover, None)
    segments, _ = decoder.transcribe(object())
    assert [s.text for s in segments] == ["ضبط"]


@pytest.mark.parametrize("action", ["pause", "cancel", "continue"])
def test_controls_during_resumed_gap_check(endpoint_case, monkeypatch, rescue_vad_import, action):
    from core.backends import nvidia_asr

    task = output_task(endpoint_case)
    pulls, waits = [], []
    rows = [dict(start=0., end=1., text="first"), dict(start=16., end=17., text="last")]
    monkeypatch.setattr(transcriber, "_rescue_collapsed", real_rescue)
    monkeypatch.setattr(nvidia_asr, "_decode_window", lambda *args: [1])
    monkeypatch.setattr(sys.modules["faster_whisper.vad"], "get_speech_timestamps",
                        lambda *args: [dict(start=0, end=15 * 16000)])

    def read():
        for i in range(4):
            pulls.append((task.cancelled, task.paused))
            if i == 0:
                task.cancelled = action == "cancel"
                task.paused = action == "pause"
            yield Segment(i * 3.5, (i + 1) * 3.5, f"recovered words in line {i}")

    def wait():
        if task.paused:
            waits.append(len(pulls))
            task.paused = False

    monkeypatch.setattr(transcriber, "MODEL", SimpleNamespace(transcribe=lambda *a, **k: (read(), None)))
    result = transcriber._rescue_resumed(task, rows, {}, False, "en", 17., None, wait, task.file_path)
    assert pulls == [(False, False)] * (1 if action == "cancel" else 4)
    assert waits == ([1] if action == "pause" else [])
    assert result[0]["text"] == "first" and result[-1]["text"] == "last"
    if action == "cancel":
        assert result == rows
    else:
        assert len(result) == 6


@pytest.mark.parametrize("fallback", [True, False])
def test_cancel_after_the_first_new_cue_preserves_it(endpoint_case, monkeypatch, fallback):
    task = output_task(endpoint_case)
    saved = [dict(start=0., end=1., text="earlier words from another sentence")]
    transcriber._write_periodic_checkpoint(task, saved, 1., "en", .9, None)
    seen = []

    def decode(restarted):
        if not restarted:
            yield Segment(0., 1., "不同" if fallback else saved[0]["text"])
            if fallback:
                return
        shift = 0 if restarted else 1
        for i in range(4):
            seen.append(task.cancelled)
            yield Segment(shift + .25 * i, shift + .25 * (i + 1), f"new {i}")

    calls = []

    def new_slice(path, start, directory):
        target = endpoint_case.audio.with_name(f"tail-{len(calls)}.wav")
        target.write_bytes(Path(path).read_bytes())
        return str(target)

    monkeypatch.setattr(transcriber, "_slice_audio_from", new_slice)

    def transcribe(path, **kwargs):
        calls.append(path)
        return decode(len(calls) > 1), SimpleNamespace(
            language="en", language_probability=.9, duration=endpoint_case.duration,
        )

    def stop(percent):
        if seen and percent > 0:
            task.cancelled = True

    monkeypatch.setattr(transcriber, "MODEL", SimpleNamespace(transcribe=transcribe))
    assert transcriber.resume_transcription(task, progress_cb=stop)
    assert task.cancelled and seen and not any(seen)
    assert len(calls) == 1 + int(fallback)
    checkpoint = _checkpoint.load_checkpoint(task.file_path)
    assert [row["text"] for row in checkpoint["segments"]] == [saved[0]["text"], "new 0"]
    assert not endpoint_case.writes


@pytest.mark.parametrize("action", ["pause", "cancel", "continue", "restart"])
def test_control_inside_repeat_buffer(endpoint_case, monkeypatch, action):
    task = output_task(endpoint_case)
    monkeypatch.setitem(transcriber.config, "loop_guard_repeats", 3)
    pulls, waits, starts = [], [], []
    trigger = 8 if action == "restart" else 2

    def read():
        for i in range(8):
            pulls.append((task.paused, task.cancelled))
            if len(pulls) == trigger:
                task.paused = action in ("pause", "restart")
                task.cancelled = action == "cancel"
            yield Segment(i / 4, (i + 1) / 4, "می‌روم")

    def decode(path, **kwargs):
        starts.append(task.paused)
        return (read() if len(starts) == 1 else iter([Segment(0, 1, "end")])), SimpleNamespace(
            language="fa", language_probability=.9, duration=endpoint_case.duration, duration_after_vad=2.)

    def acknowledge(paused):
        if paused:
            waits.append(len(pulls))
            task.paused = False

    monkeypatch.setattr(transcriber, "set_job_paused", acknowledge)
    monkeypatch.setattr(transcriber, "MODEL", SimpleNamespace(transcribe=decode))
    transcriber.transcribe(task)
    assert pulls == [(False, False)] * (2 if action == "cancel" else 8)
    assert starts == ([False] if action == "cancel" else [False, False])
    assert waits == ([trigger] if action in ("pause", "restart") else [])
    if action == "cancel":
        assert _checkpoint.load_checkpoint(task.file_path)["last_end_time"] == .25
        assert not endpoint_case.writes
    else:
        assert [s["text"] for s in endpoint_case.writes[-1]] == ["می‌روم", "end"]


@pytest.mark.parametrize("action", ["pause", "cancel", "continue", "original"])
def test_control_between_gap_scans(endpoint_case, monkeypatch, rescue_vad_import, action):
    from core.backends import nvidia_asr

    task = output_task(endpoint_case)
    rows = [dict(start=i, end=i + 1, text="speech") for i in (0, 16, 32)]
    if action == "original":
        task.vocal_render = "vocals"
        task._check_post_audio = lambda: None
    reads, scans, waits = [], [], []

    def window(*args):
        reads.append(task.paused)
        return [1]

    def scan(*args):
        scans.append(task.paused)
        if len(scans) == 1:
            task.paused = action != "continue"
        return []

    def wait():
        if task.paused:
            waits.append(len(reads))
            task.cancelled = action == "cancel"
            task.paused = False

    monkeypatch.setattr(transcriber, "MODEL", object())
    monkeypatch.setattr(nvidia_asr, "_decode_window", window)
    monkeypatch.setattr(sys.modules["faster_whisper.vad"], "get_speech_timestamps", scan)
    assert real_rescue(task, rows, task.file_path, {}, False, "en", 33., None, before_piece=wait) == rows
    assert reads == scans == [False] * {"cancel": 1, "original": 4}.get(action, 2)
    assert waits == ([] if action == "continue" else [1])


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_control_during_resume_fallback_slice(endpoint_case, monkeypatch, action):
    task = output_task(endpoint_case)
    saved = [dict(start=0., end=1., text="earlier words from another sentence")]
    transcriber._write_periodic_checkpoint(task, saved, 1., "en", .9, None)
    calls = []

    def cut(path, start, directory):
        target = endpoint_case.audio.with_name(f"cut-{len(calls)}.wav")
        target.write_bytes(Path(path).read_bytes())
        if calls:
            task.cancelled = action == "cancel"
            task.paused = action == "pause"
        return str(target)

    def decode(path, **kwargs):
        calls.append((task.paused, task.cancelled))
        return iter([Segment(0., 1., "不同" if len(calls) == 1 else "new")]), SimpleNamespace(
            language="en", language_probability=.9, duration=endpoint_case.duration)

    monkeypatch.setattr(transcriber, "set_job_paused", lambda paused: setattr(task, "paused", False))
    monkeypatch.setattr(transcriber, "_slice_audio_from", cut)
    monkeypatch.setattr(transcriber, "MODEL", SimpleNamespace(transcribe=decode))
    assert transcriber.resume_transcription(task)
    assert calls == [(False, False)] * (1 if action == "cancel" else 2)
    assert bool(endpoint_case.writes) == (action == "pause")
    if action == "cancel":
        assert _checkpoint.load_checkpoint(task.file_path)["segments"] == saved
