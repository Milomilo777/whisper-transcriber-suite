"""Batched subtitles may use alignment without exporting karaoke tracks."""
import json
from types import SimpleNamespace

import pytest

from core import transcriber as tr
from tests.core.test_transcription_endpoint_bounds import Segment, Word, endpoint_case, output_task


@pytest.mark.parametrize("language,token,resume", [
    ("en", "home", False), ("fa", "می‌روم", True), ("zh", "回家", False),
])
def test_batched_subtitle_clocks_stay_private(endpoint_case, monkeypatch, language, token, resume):
    monkeypatch.setattr(tr, "_pcm_duration", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setitem(tr.config, "vad_enabled", True)
    task = output_task(endpoint_case)
    task.output_formats = ["srt", "vtt", "ass", "json", "txt"]
    tokens = [token + str(i) for i in range(50)]
    text = ("" if language == "zh" else " ").join(tokens)

    def run(audio, **options):
        times = [Word(i / 2, i / 2 + .5, w) for i, w in enumerate(tokens)]
        seg = Segment(0., 25., text, times if options["word_timestamps"] else None)
        return iter([seg]), SimpleNamespace(language=language, language_probability=.95, duration=50.)

    model = SimpleNamespace(transcribe=run)
    monkeypatch.setattr(tr, "MODEL", model)
    monkeypatch.setattr(tr, "PIPELINE", model)
    if resume:
        tr._write_periodic_checkpoint(task, [dict(start=0., end=10., text="قبل")], 10., language, .95, None)
        monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (cursor, ""))
        assert tr.resume_transcription(task)
    else:
        tr.transcribe(task)

    def read(ext):
        return endpoint_case.audio.with_suffix("." + ext).read_text("utf8")
    saved = json.loads(read("json"))[-1]
    assert saved["text"] == text and not any("words" in k for k in saved)
    blocks = read("srt").strip().split("\n\n")[int(resume):]
    assert len(blocks) >= 4
    assert "".join("".join(b.splitlines()[2:]).replace(" ", "") for b in blocks) == "".join(tokens)
    if resume:
        assert blocks[0].splitlines()[1].startswith("00:00:10,000")
    assert read("vtt").count(" --> ") == read("ass").count("Dialogue: ") == len(blocks) + int(resume)
    assert "<c>" not in read("vtt") and r"{\k" not in read("ass")
    tr._save_partial_subtitles(task, endpoint_case.writes[-1], None, language, corrected=True)
    assert read("partial.srt") == read("srt")


@pytest.mark.parametrize("batched,formats,asked,expected", [
    (False, ["srt"], False, False), (True, ["json", "txt"], False, False),
    (True, ["vtt"], False, True), (True, ["ass"], False, True), (True, ["json"], True, True),
])
def test_only_batched_subtitles_need_extra_alignment(endpoint_case, monkeypatch, batched, formats, asked, expected):
    calls = []

    def run(audio, **kwargs):
        calls.append(kwargs)
        return iter(()), SimpleNamespace(language="en", duration=2.)
    task = output_task(endpoint_case)
    task.output_formats = formats
    monkeypatch.setitem(tr.config, "word_timestamps", asked)
    monkeypatch.setattr(tr, "PIPELINE", SimpleNamespace(transcribe=run))
    monkeypatch.setattr(tr, "MODEL", SimpleNamespace(transcribe=run))
    runner = tr._whisper_runner(task, batched=batched)
    options = dict(vad_filter=True, batch_size=2, word_timestamps=asked)
    runner.transcribe(task.file_path, **options)
    assert calls[-1]["word_timestamps"] is expected
    assert tr.config["word_timestamps"] is asked


def test_alignment_preserves_the_original_decode_windows(monkeypatch):
    import numpy as np
    import faster_whisper.transcribe as fw
    from core import speech_collect
    from core.backends import faster_whisper_be as be

    rate = 16000
    chunks = [dict(start=rate, end=15 * rate), dict(start=20 * rate, end=32 * rate)]
    assert speech_collect.install()
    with speech_collect.batch_source_bounds():
        _, metadata = fw.collect_chunks(np.zeros(32 * rate, np.float32), chunks, rate, max_duration=15)
    model = object.__new__(be.WhisperModel)
    model.feature_extractor = SimpleNamespace(sampling_rate=rate)
    model.frames_per_second = 100
    model.time_precision = .02
    pipeline = be.BatchedInferencePipeline(model)
    tokenizer = SimpleNamespace(timestamp_begin=100, decode=lambda tokens: "hello")
    options = SimpleNamespace(word_timestamps=True, without_timestamps=True, temperatures=[0.],
                              prepend_punctuations="", append_punctuations="")
    monkeypatch.setattr(pipeline, "generate_segment_batched", lambda *args: (
        None, [dict(tokens=[42], avg_logprob=-.2, no_speech_prob=.1) for _ in chunks],
    ))

    def align(groups, *args):
        for group, start in zip(groups, (2., 16.)):
            group[0].update(start=start, end=start + 1, words=[
                dict(start=start, end=start + 1, word="hello", probability=.9)])
        return 0.

    monkeypatch.setattr(model, "add_word_timestamps", align)
    raw = pipeline._batched_segments_generator([None, None], tokenizer, metadata, 2, options, False)
    restored = list(fw.restore_speech_timestamps(raw, chunks, rate))
    stats = tr._loop_guard.LoopGuardStats()
    private = [tr._guarded_segment_to_dict(s, False, stats, batched=True) for s in restored]
    public = [tr._guarded_segment_to_dict(s, True, stats, batched=True) for s in restored]
    assert [(s["start"], s["end"]) for s in private] == [(1., 15.), (20., 32.)]
    assert [(s["start"], s["end"]) for s in public] == [(3., 4.), (22., 23.)]


def test_resumed_partial_window_never_expands_into_saved_speech(endpoint_case, monkeypatch):
    monkeypatch.setattr(tr, "_pcm_duration", lambda *a, **kw: None)
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.)
    monkeypatch.setitem(tr.config, "word_timestamps", False)
    monkeypatch.setitem(tr.config, "vad_enabled", True)
    task = output_task(endpoint_case)
    prior = "This is the saved sentence."
    tr._write_periodic_checkpoint(task, [dict(start=0., end=5., text=prior)], 5., "en", .95, None)
    text = prior + " Now we continue."
    words = [Word(i, i+1, " " + w) for i, w in enumerate(text.split())]
    line = SimpleNamespace(start=0., end=8., text=text, words=words,
                           _decode_window_start=0., _decode_window_end=10.)
    model = SimpleNamespace(transcribe=lambda *a, **kw: (
        iter([line]), SimpleNamespace(language="en", language_probability=.95, duration=60.)))
    monkeypatch.setattr(tr, "MODEL", model)
    monkeypatch.setattr(tr, "PIPELINE", model)
    assert tr.resume_transcription(task)
    first, last = json.loads(endpoint_case.audio.with_suffix(".json").read_text("utf8"))
    assert last["text"] == "Now we continue."
    assert last["start"] >= first["end"]


def test_incomplete_private_alignment_keeps_unaligned_clock():
    cue = dict(start=0., end=20., text="one two three", _subtitle_words=[dict(word="one", start=2., end=2.1)])
    assert tr._display_cues([cue], "en") == [dict(start=0., end=20., text="one two three")]


def test_private_clocks_are_absent_from_output_recovery(endpoint_case):
    from pathlib import Path

    source = str(endpoint_case.audio)
    rows = [dict(start=0., end=1., text="one", _subtitle_words=[dict(word="one", start=0., end=1.)])]
    for path in (tr._keep_output_recovery(source, rows, "en", None, "failure"),
                 tr._keep_timing_recovery(source, rows, "failure")):
        assert "_subtitle_words" not in Path(path).read_text("utf8")
    assert "_subtitle_words" in rows[0]


def test_one_fully_aligned_word_uses_its_actual_time():
    cue = dict(start=0., end=16., text="2002", _subtitle_words=[dict(start=2., end=3., word="2002")])
    assert tr._display_cues([cue], "en") == [dict(start=2., end=3., text="2002")]
