"""Decoder boundary regressions."""
import pytest

from core import loop_guard


@pytest.mark.parametrize("answer", ["Six.", "می‌روم", "لا", "你好", "ไม่", "vâng"])
def test_timed_answer(answer):
    question = dict(start=0, end=2, text="A " + answer + " B?")
    reply = dict(start=2.1, end=2.24, text=answer,
                 words=[dict(word=answer, start=2.1, end=2.24, probability=.99)])
    kept = loop_guard.collapse_micro_cues([question, reply])
    assert len(kept) == 2 and kept[1]["text"] == answer
    assert not kept[1].get("suspect") or answer in ("می‌روم", "vâng")


def test_uncertain_echo():
    answer = dict(start=0, end=.2, text="Six.")
    other = dict(start=.3, end=2, text="Six or seven?")
    kept = loop_guard.collapse_micro_cues([answer, other])
    assert len(kept) == 2 and kept[0]["suspect_reason"] == "repetition"
    assert "suspect" not in answer
    assert loop_guard.collapse_micro_cues([dict(answer, end=0), dict(other, start=0)]) == [dict(other, start=0)]


@pytest.mark.parametrize("requested,expected", [(2, (1, 2)), (-1, None), (1, None)])
def test_speaker_shortfall(monkeypatch, requested, expected):
    from core import diarization as d, transcriber as tr, worker
    from app.services.transcription_service import _apply_done_metadata

    monkeypatch.setattr(tr, "config", dict(diarization_enabled=True, diarization_num_speakers=requested,
                                          alignment="none", auto_chapters_enabled=False))
    monkeypatch.setattr(tr, "_release_asr_for_diarization", lambda: None)
    monkeypatch.setattr(d, "is_available", lambda: True)
    monkeypatch.setattr(d, "diarize", lambda *a, **kw: [d.DiarSegment(0, 2, "A"), d.DiarSegment(4, 6, "B")])
    task = tr.TranscriptionTask("talk.wav")
    rows = [dict(start=0, end=1, text="می‌روم")]
    messages = []
    assert tr._run_post_pipeline(task, rows, "fa", messages.append) == 1
    assert rows[0]["speaker"] == "A" and not task.speaker_labels_missing
    assert any("Auto" in m and "1/2" in m for m in messages) == bool(expected)
    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **kw: events.append(kw))
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    monkeypatch.setattr(worker, "record", lambda: None)
    worker._emit_done(task, task.file_path, "test")
    parent = tr.TranscriptionTask("talk.wav")
    _apply_done_metadata(parent, events[0])
    assert parent.speaker_shortfall == expected
    _apply_done_metadata(parent, {})
    assert parent.speaker_shortfall is None


@pytest.mark.parametrize("pattern", [("Goodbye.", "See you tomorrow."), ("می‌روم", "برگشتم", "سلام")])
def test_cycle(pattern):
    from core.hallucination import annotate_segments

    rows = [dict(text=t) for t in pattern * 4]
    assert annotate_segments(rows[:-1]) == 0
    rows[0].update(suspect=True, suspect_reason="prior")
    rows.append(dict(text="New speech"))
    assert annotate_segments(rows) == len(rows) - 2
    assert rows[0]["suspect_reason"] == "prior" and "suspect" not in rows[-1]
    assert [s["text"] for s in rows[:-1]] == list(pattern * 4)
    assert annotate_segments(rows) == 0
    assert annotate_segments([dict(text=pattern[0]) for _ in range(20)]) == 0


@pytest.mark.parametrize("char", ["7", "۷", "フ", "آ", "I"])
def test_extreme_run(char):
    from core.hallucination import annotate_segments

    rows = [dict(text="8,4195" + char * n) for n in (31, 32, 100)]
    assert annotate_segments(rows) == 2
    assert "suspect" not in rows[0] and rows[1]["suspect_reason"] == "repetition"
    assert rows[-1]["text"] == "8,4195" + char * 100
    assert annotate_segments([dict(text="!" * 100)]) == 0


@pytest.mark.parametrize("names,context", [(300, 300), (2, 300), (223, 1), (2, 221), (300, 0), (0, 300)])
def test_prompt_budget(names, context):
    from types import SimpleNamespace
    from core.backends.faster_whisper_be import WhisperModel

    model = object.__new__(WhisperModel)
    model.max_length = 448
    messages = []
    model._hint_log = messages.append
    tok = SimpleNamespace(encode=lambda text: [9] * len(text.strip()), sot_prev=1,
                          sot_sequence=[2, 3, 4], no_timestamps=5)
    previous = list(range(10, 10 + context))
    result = model.get_prompt(tok, previous, without_timestamps=True, hotwords="名" * names)
    room = max(0, 223 - names)
    assert result == [1] + [9] * min(names, 223) + (previous[-room:] if room else []) + [2, 3, 4, 5]
    assert any("Hotwords" in msg for msg in messages) == (names > 223)
    assert any("Initial prompt" in msg for msg in messages) == (context > room)
    assert all("名" not in msg for msg in messages)


def test_prompt_warning_is_local_to_job(monkeypatch):
    from types import SimpleNamespace
    from core import transcriber as tr

    model = object.__new__(tr.WhisperModel)
    model.max_length = 448
    monkeypatch.setattr(tr, "MODEL", model)
    messages = []
    decoder = tr._whisper_runner(tr.TranscriptionTask("talk.wav"), log_cb=messages.append)
    view = decoder._runner({"initial_prompt": "abc", "hotwords": "名"})
    tok = SimpleNamespace(encode=lambda text: [9] * 224, sot_prev=1, sot_sequence=[2])
    for _ in range(2):
        view.get_prompt(tok, [1], hotwords="名")
    assert len(messages) == 2 and not hasattr(model, "_hint_log")
