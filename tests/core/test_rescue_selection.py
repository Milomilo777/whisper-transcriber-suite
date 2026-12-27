"""Rescue limits prioritize collapsed text and report unexamined stretches."""
from core import collapse_rescue as cr
import pytest


def segment(start, end, text):
    return {"start": start, "end": end, "text": text}


def reading(start, end):
    return [segment(start, end, "one two three four five six seven eight")]


@pytest.mark.parametrize("reading", ["music " * 6, "thank you. " * 3, "here we go! " * 3])
def test_a_loop_inside_one_cue_cannot_replace_the_original(reading):
    old = [segment(0, 20, "Do not sign")]
    result, report = cr.rescue(old, 20, lambda a, b: [(0, 10)], lambda a, b: [segment(a, b, reading)])
    assert result == old and report.kept
    assert cr.accept(old, [segment(0, 10, "go go go and get help")])[0]


@pytest.mark.parametrize("reading", ["... ... ... ... ... ...", "Yes ! ! ! ! !"])
def test_punctuation_does_not_buy_a_replacement(reading):
    old = [segment(0, 20, "Do not sign")]
    assert not cr.accept(old, [segment(0, 10, reading)])[0]


def test_silent_gaps_cannot_starve_a_later_collapsed_window():
    normal = [segment(20 + i * 21, 21 + i * 21, "normal words") for i in range(21)]
    end = normal[-1]["end"]
    collapsed = segment(end, end + 30, "hm")
    original = normal + [collapsed]
    checked = []

    def speech(start, stop):
        checked.append((start, stop))
        return [(start, stop)] if start == end else []

    result, report = cr.rescue(original, end + 30, speech, reading)
    assert any(a == end for a, _b, _old, _new in report.rescued)
    assert all(result[i] is item for i, item in enumerate(normal))
    assert not any(item is collapsed for item in result)
    assert len(checked) <= cr.MAX_SPANS


def test_every_collapsed_window_beyond_the_check_limit_is_reported(monkeypatch):
    monkeypatch.setattr(cr, "MAX_RESCUED_FRACTION", 1.0)
    original = [segment(i * 30, (i + 1) * 30, "hm") for i in range(cr.MAX_SPANS + 2)]
    checked = []

    def speech(start, end):
        checked.append((start, end))
        return [(start, end)]

    _out, report = cr.rescue(original, len(original) * 30, speech, reading)
    accounted = {(a, b) for a, b, *_ in report.rescued + report.kept}
    assert accounted == {(item["start"], item["end"]) for item in original}
    assert len(checked) <= cr.MAX_SPANS
    assert len(report.rescued) == cr.MAX_SPANS
    assert all("limit" in why for _a, _b, why in report.kept)


def test_unexamined_gaps_are_not_silently_treated_as_speechless():
    original = [segment(20 + i * 21, 21 + i * 21, "normal words") for i in range(cr.MAX_SPANS + 2)]
    checked = []

    def speech(start, end):
        checked.append((start, end))
        return []

    result, report = cr.rescue(original, original[-1]["end"], speech, reading)
    assert all(a is b for a, b in zip(result, original))
    assert len(checked) == cr.MAX_SPANS
    assert len(report.kept) == 2
    assert all("limit" in why for _a, _b, why in report.kept)


def test_short_pauses_do_not_use_up_the_checks_before_a_long_gap():
    original = [segment(20 + i * 21, 21 + i * 21, "normal words") for i in range(cr.MAX_SPANS + 2)]
    end = original[-1]["end"]
    result, report = cr.rescue(original, end + 29, lambda a, b: [(a, b)] if a == end else [], reading)
    assert [(a, b) for a, b, *_ in report.rescued] == [(end, end + 29)]
    assert [item["start"] for item in result] == sorted(item["start"] for item in result)


def test_prioritized_selection_still_splices_in_original_time_order():
    before, collapsed, after = segment(0, 1, "original start"), segment(20, 50, "hm"), segment(50, 51, "original end")

    def read(start, end):
        label = "gap" if start < 20 else "collapsed"
        return [segment(start, end, label + " one two three four five six seven")]

    result, report = cr.rescue([before, collapsed, after], 51, lambda a, b: [(a, b)], read)
    assert len(report.rescued) == 2
    assert result[0] is before and result[-1] is after
    assert not any(item is collapsed for item in result)
    assert [item["start"] for item in result] == sorted(item["start"] for item in result)
    assert any(item["text"].startswith("gap ") for item in result)
    assert any(item["text"].startswith("collapsed ") for item in result)


@pytest.mark.parametrize("has_collapsed_tail", [False, True])
def test_transcriber_delivers_recovered_tail_and_limit_warnings(monkeypatch, has_collapsed_tail):
    """Exercise the real caller, selection, shifting and log callback together."""
    import sys
    from types import ModuleType, SimpleNamespace

    import numpy as np
    from core import transcriber as tr
    from core.backends import nvidia_asr

    original = [segment(20 + i * 21, 21 + i * 21, "normal words")
                for i in range(cr.MAX_SPANS + 2)]
    tail_start = original[-1]["end"]
    if has_collapsed_tail:
        original.append(segment(tail_start, tail_start + 30, "hm"))
    duration = original[-1]["end"]
    checked, decoded, messages, paused = [], [], [], []
    vad = ModuleType("faster_whisper.vad")

    def speech(audio, options):
        start, end = map(float, audio)
        checked.append((start, end))
        return ([{"start": 0, "end": int((end - start) * cr.SAMPLE_RATE)}]
                if has_collapsed_tail and start == tail_start else [])

    def decode(path, start, end):
        decoded.append((start, end))
        # Synthetic metadata for the stub VAD/model; no real PCM is inferred.
        return np.array([start, end], dtype=np.float64)

    def transcribe(audio, **kwargs):
        assert kwargs["vad_filter"] is False
        assert kwargs["condition_on_previous_text"] is False
        return [SimpleNamespace(start=0.0, end=float(audio[1] - audio[0]),
                                text="one two three four five six seven eight")], None

    vad.VadOptions = lambda **kwargs: SimpleNamespace(**kwargs)
    vad.get_speech_timestamps = speech
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setattr(sys.modules["faster_whisper"], "vad", vad, raising=False)
    monkeypatch.setattr(tr, "MODEL", object())
    monkeypatch.setattr(tr, "_LM_RUNNER", SimpleNamespace(slot=None))
    monkeypatch.setattr(tr, "mixed_language_pair", lambda task: None)
    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **k: SimpleNamespace(transcribe=transcribe))
    monkeypatch.setattr(nvidia_asr, "_decode_window", decode)
    result = tr._rescue_collapsed(
        SimpleNamespace(cancelled=False, file_path="synthetic.wav"), original,
        "synthetic.wav", {}, False, "en", duration, messages.append,
        before_piece=lambda: paused.append(True),
    )
    assert len(checked) == cr.MAX_SPANS
    assert all(result[i] is item for i, item in enumerate(original[:cr.MAX_SPANS + 2]))
    warnings = [line for line in messages if line.startswith("WARN:")]
    assert len(warnings) == (3 if has_collapsed_tail else 2)
    assert all("speech-check limit" in line for line in warnings)
    if has_collapsed_tail:
        recovered = result[cr.MAX_SPANS + 2:]
        assert recovered[0]["start"] == tail_start and recovered[-1]["end"] == duration
        assert all(a["end"] == b["start"] for a, b in zip(recovered, recovered[1:]))
        assert all(item["text"].startswith("one two") for item in recovered)
        assert original[-1]["text"] == "hm"
        assert paused and len(decoded) > len(checked)
        assert any(line.startswith("Read ") for line in messages)
    else:
        assert not paused and len(decoded) == len(checked)


@pytest.mark.parametrize("text", ["می‌روم خانه", "回家", "go home"])
def test_rescue_budget_prefers_missing_voice_and_reports_times(monkeypatch, text):
    from app.domain.status_line import problem_line

    monkeypatch.setattr(cr, "MIN_BUDGET_S", 0)
    rows = [segment(0, 20, text), segment(40, 41, text), segment(60, 61, text)]
    calls = []

    def voice(start, end):
        calls.append(start)
        return [(start, start + {0: 18.1, 20: 18, 41: 16}[start])]

    _, report = cr.rescue(rows, 61, voice, reading)
    assert calls == [0, 20, 41]
    assert [r[:2] for r in report.rescued] == [(20, 40)]
    assert [r[:2] for r in report.kept] == [(0, 20), (41, 60)]
    assert [problem_line(line).split()[0] for line in report.lines() if line.startswith("WARN:")] == [
        "0:00-0:20", "0:41-1:00"]


def test_budget_charges_joined_pieces_and_keeps_looking_for_a_fit(monkeypatch):
    monkeypatch.setattr(cr, "MIN_BUDGET_S", 0)
    rows = [segment(20, 21, "one"), segment(49, 50, "two"), segment(79, 80, "three")]
    runs = {0: [(0, 5), (9, 14)], 21: [(21, 32)], 50: [(50, 60)]}
    _, report = cr.rescue(rows, 80, lambda a, b: runs[a], reading)
    assert [r[:2] for r in report.rescued] == [(0, 20), (50, 79)]
    assert [r[:2] for r in report.kept] == [(21, 49)]


@pytest.mark.parametrize("gap", [5, 7, 14.99])
def test_short_interior_gap_needs_sustained_voice(gap):
    rows = [segment(110, 112, "می‌روم خانه"), segment(112 + gap, 114 + gap, "我回来了")]
    calls = []

    def voice(start, end):
        calls.append((start, end))
        return [(start, start + 4.8)]

    out, report = cr.rescue(rows, 24 + gap, voice, reading, origin=100)
    assert calls == [(112, 112 + gap)]
    assert out[0] is rows[0] and out[-1] is rows[1]
    assert len(out) == 3 and out[1]["suspect"] and len(report.rescued) == 1


@pytest.mark.parametrize("gap,runs", [
    (4.99, [(1, 5.99)]), (7, []), (7, [(1, 5.79)]), (14, [(1, 5), (6, 10), (11, 15)])])
def test_short_pause_and_fragmented_noise_stay_empty(gap, runs):
    rows = [segment(0, 1, "hello"), segment(1 + gap, 3 + gap, "again")]
    out, report = cr.rescue(rows, 3 + gap, lambda a, b: runs, lambda *_: pytest.fail("noise"))
    assert out == rows and report.lines() == [] and report.found == int(gap >= 5)


@pytest.mark.parametrize("end,text", [(18.2, "می‌روم به خانه و برمی‌گردم"), (23, "今天我们回家了"),
                                     (13, "we are all going home"), (8, "we are all going home")])
@pytest.mark.parametrize("stem", [False, True])
def test_read_missing_end_before_warning(monkeypatch, end, text, stem):
    import sys
    from types import SimpleNamespace
    from core import transcriber as tr
    from core.backends import nvidia_asr
    from app.domain.status_line import problem_line

    task = SimpleNamespace(cancelled=False, file_path="صدا.wav", _audio_end=28)
    if stem:
        task.vocal_render = "separated"
        task._check_post_audio = lambda: None
        monkeypatch.setattr(tr, "_audio_input", lambda task: "dry")
    old = [segment(0, end, "all of these original words stay here")]
    logs, reads = [], []
    monkeypatch.setattr(tr, "MODEL", object())
    monkeypatch.setattr(tr, "mixed_language_pair", lambda task: None)
    monkeypatch.setattr(nvidia_asr, "_decode_window", lambda path, a, b: [a, b] if not stem or path == "dry" else [])
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", SimpleNamespace(
        VadOptions=lambda **kw: None, get_speech_timestamps=lambda audio, opts: [
            dict(start=0, end=round((4.3 if stem else audio[1] - audio[0]) * 16000))]))

    def read(audio, **kw):
        reads.append(audio)
        return [SimpleNamespace(start=0, end=audio[1] - audio[0], text=text)], None

    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **kw: SimpleNamespace(transcribe=read))

    def run(rows):
        return tr._rescue_collapsed(task, rows, task.file_path, {}, False, "fa", 28, logs.append)

    new = run(old)
    assert reads and new[0] is old[0] and new[-1]["suspect"]
    assert new[-1]["end"] == pytest.approx(end + 4.3 if stem else 28)
    if stem:
        assert reads == [[end, end + 4.3]]
        return
    assert run(new) == new and not any(map(problem_line, logs))
    text = ""
    assert run(old) == old
    assert [p for line in logs if (p := problem_line(line))] == [
        f"0:{int(end):02d}-0:28 may be missing words."]
    task.cancelled = True
    count = len(reads)
    assert run(old) == old and len(reads) == count


@pytest.mark.parametrize("runs,read", [
    ([(18, 22), (23, 27)], True), ([(19, 23.3)], True),
    ([(18, 19), (20, 21), (25, 26)], False), ([], False)])
def test_short_tail_with_pauses(runs, read):
    old = [segment(0, 18, "original words")]
    spans = cr.find_suspect_spans(old, 28, 0, 28)
    new, report = cr.rescue(old, 28, lambda a, b: runs, reading, spans=spans)
    assert (len(new) == 2) == read and not report.kept


@pytest.mark.parametrize("lost", [18, 27])
def test_partly_read_tail_still_warns(lost):
    old = [segment(0, 18, "original words")]
    new, report = cr.rescue(old, 36, lambda a, b: [(18, 36)], lambda a, b: reading(a, b) if a != lost else [])
    assert len(new) == 2 and new[-1]["end"] == (36 if lost == 18 else 27)
    assert [k[:2] for k in report.kept] == [(lost, lost + 9)]


@pytest.mark.parametrize("runs,noticed", [
    ([(48, 48.93), (108, 108.86), (138, 139.02), (169, 170.15), (170.5, 171.52), (198, 198.93)], True),
    ([(48, 48.93), (108, 108.86), (138, 139.02), (169, 170.15), (198, 198.93)], False),
    ([(18.1, 19.86), (21.8, 22.66), (26.3, 27.23), (47.6, 48.46)], False),
    ([(20, 21.2), (22, 22.9)], False), ([], False)])
def test_weak_voice_at_the_end_needs_repeated_evidence(runs, noticed):
    old = [segment(0, 18, "opening words")]
    calls = []
    new, report = cr.rescue(old, 215, lambda a, b: runs, lambda a, b: calls.append((a, b)) or [])
    assert new == old and bool(calls) == noticed and bool(report.kept) == noticed
