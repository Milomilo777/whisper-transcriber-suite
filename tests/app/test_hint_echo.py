"""Spelling hints are evidence for review only."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import hallucination as hall
from tests.core.test_loop_guard_transcriber import Engine, Seg, Word, _wire, t  # noqa: F401

NAMES = "Amelia, Bennett, Carmen, Dimitri"


def cue(text=NAMES, p=0.4):
    return dict(start=0, end=4, text=text,
                words=[dict(word=w, probability=p) for w in text.split()])


@pytest.mark.parametrize("names", [
    NAMES, "می‌گوید, دوستان, ایرانیا, دانشگاه", "العربية, القاهرة, المدرسة, الكتابة",
    "北京大学生, 上海图书馆, 广东博物馆, 南京大学生",
    "กรุงเทพมหานคร, ประเทศไทย, เชียงใหม่, ภาษาไทย",
    "Nguyễn, Thành, Phương, Trường",
])
def test_order(names):
    row = cue("Welcome. " + names)
    row["words"][0]["probability"] = 1
    assert hall.hint_echo(row, names + ", Another")
    assert not hall.hint_echo(cue(", ".join(reversed(names.split(", ")))), names)
    assert not hall.hint_echo(cue(names.replace("‌", "") if "‌" in names else names + "x"), names)


@pytest.mark.parametrize("text", ["A, B, C, D", "Amelia, Bennett, Carmen, Carmen",
                                  "Welcome " + NAMES, NAMES + ", fragment", NAMES[8:],
                                  NAMES.replace(",", ""), "Alice, Bobby, Carol, Dave"])
def test_not_a_list(text):
    hints = text if text.startswith(("A,", "Alice", "Amelia, Bennett, Carmen, Carmen")) else NAMES
    assert not hall.hint_echo(cue(text), hints)


def test_span():
    assert not hall.hint_echo(cue(p=.60), NAMES)
    assert not hall.hint_echo(cue("Welcome. " + NAMES, .61), NAMES)
    row = cue("Welcome. " + NAMES, .59)
    row["words"][0].pop("probability")
    assert hall.hint_echo(row, NAMES)
    row["words"][1].pop("probability")
    assert not hall.hint_echo(row, NAMES)
    assert not hall.hint_echo(dict(cue(), words=cue("other")["words"]), NAMES)


def test_exact_mapping():
    row = cue()
    row["words"].insert(0, dict(word="extra", probability=.1))
    assert not hall.hint_echo(row, NAMES)
    assert not hall.hint_echo(cue("Hello. " + NAMES, .6), NAMES)
    assert hall.hint_echo(cue("Hello! " + NAMES.upper().replace(",", "،")), NAMES)


@pytest.mark.parametrize("second", [None, "prefix", "truncated", "changed", "retry"])
def test_admission(monkeypatch, second):
    from core import transcriber as tr
    model = object.__new__(tr.WhisperModel)
    model.max_length = 448
    monkeypatch.setattr(tr, "MODEL", model)
    decoder = tr._whisper_runner(tr.TranscriptionTask("talk.wav"))
    capture = decoder.hint_capture = hall.HintCapture()
    view = decoder._runner({"hotwords": NAMES})
    tok = SimpleNamespace(encode=lambda text: list(range(len(text))), sot_prev=1, sot_sequence=[2], timestamp_begin=3)
    view.get_prompt(tok, [], hotwords=NAMES)
    if second == "retry":
        decoder._recover = Mock()
        decoder._retry({}, "out_of_memory")
    if second == "truncated":
        tok.encode = lambda text: [9] * 224
    view.get_prompt(tok, [], prefix="Hi" if second == "prefix" else None,
                    hotwords="Other" if second == "changed" else NAMES)
    view.get_prompt(tok, [], hotwords=NAMES)
    assert (capture.hints == NAMES) == (second is None)
    capture.clear()
    assert not capture.hints and not hasattr(model, "_hint_capture")


def test_reload_and_quality(monkeypatch):
    from app.dialogs import transcript_viewer as tv
    from core.writers import json_writer
    from tests.app.test_viewer_flags import _viewer
    viewer = _viewer(monkeypatch)
    row = cue("keep. " + NAMES)
    capture = hall.HintCapture()
    capture.observe(NAMES)
    capture.consider(row)
    capture.mark([row])
    assert row["suspect_reason"] == "hint-echo"
    viewer.segments = json.loads(json_writer.write([row]))
    viewer._populate_listbox()
    viewer._next_flag()
    viewer.tree.see.assert_called_with("0")
    assert "spelling" in tv._cue_flags(viewer.segments, 0).suspect
    viewer._qc_tree = Mock()
    viewer._qc_tree.selection.return_value = ()
    viewer._qc_profiles = {}
    viewer._qc_snapshot = None
    viewer._qc_language_var = viewer._qc_limits_var = viewer._qc_summary_var = Mock()
    viewer._render_quality = Mock()
    tv.TranscriptViewer._refresh_quality(viewer)
    viewer._qc_code = "hint-echo"
    assert len(viewer._visible_quality()) == 1
    row["suspect_reason"] = "repetition"
    capture.mark([row])
    assert row["suspect_reason"] == "repetition"


@pytest.mark.parametrize("mode", ["fresh", "off", "translate", "fallback", "cancel", "correction", "downgrade",
                                  "missing", "resume", "batch"])
def test_decode(t, tmp_path, monkeypatch, mode):
    import numpy as np
    from core.task import TranscriptionTask
    from core.backends.faster_whisper_be import WhisperModel

    audio = tmp_path / "گفت‌وگو.wav"
    audio.write_bytes(b"audio")
    task = TranscriptionTask(str(audio))
    task.language = "en"
    monkeypatch.setitem(t.config, "model", {"name": "small"})
    monkeypatch.setitem(t.config, "whisper_model", "small")
    if mode == "resume":
        task.resume_from_checkpoint = "prior"
    if mode == "translate":
        task.whisper_task = "translate"
    for key, value in (("hotwords", NAMES), ("word_timestamps", True),
                       ("hallucination_detect_enabled", mode != "off")):
        monkeypatch.setitem(t.config, key, value)
    captures = []

    class Model(Engine, WhisperModel):
        max_length = 448

        def transcribe(self, audio_path, **kwargs):
            tok = SimpleNamespace(encode=lambda text: [1], sot_prev=1, sot_sequence=[2])
            self.get_prompt(tok, [], hotwords=kwargs["hotwords"])
            if getattr(self, "_hint_capture", None):
                captures.append(self._hint_capture)
            if mode == "cancel":
                task.cancelled = True
            return Engine.transcribe(self, audio_path, **kwargs)

    seg = Seg(0, 4, NAMES, [Word(i, i+1, w, np.mean([.25])) for i, w in enumerate(NAMES.split())])
    seg.temperature = .2 if mode == "fallback" else 0
    if mode == "correction":
        seg = Seg(0, 4, "roster", [Word(0, 4, "roster", .25)])
        def correct(task, rows, *args):
            rows[0].update(cue())
            return 0
        monkeypatch.setattr(t, "_run_post_pipeline", correct)
    if mode == "downgrade":
        def fallback(*args):
            monkeypatch.setattr(t, "_DEVICE_DOWNGRADED", True)
            return 0
        monkeypatch.setattr(t, "_run_post_pipeline", fallback)
    if mode == "missing":
        seg.words[0] = SimpleNamespace(start=0, end=1, word="Amelia,")
    model = Model([seg])
    _, written = _wire(t, monkeypatch, tmp_path, model, batched=mode == "batch")
    t.transcribe(task)
    assert all(c.hints == "" for c in captures)
    assert not hasattr(model, "_hint_capture")
    if mode != "cancel":
        assert bool(written["segs"][0].get("suspect")) == (mode == "fresh")


def test_duplicate_clock_and_pause():
    from core.segment_ops import tidy_decoded_times

    capture = hall.HintCapture()
    capture.observe(NAMES)
    low, high = cue(), cue(p=.95)
    capture.consider(low)
    capture.consider(high)
    capture.mark([low, high])
    assert low["suspect"] and not high.get("suspect")
    row = cue("Welcome. " + NAMES)
    row["end"] = 10
    for word, start in zip(row["words"], [0, 6, 7, 8, 9]):
        word.update(start=start, end=start+1)
    capture.consider(row)
    split = tidy_decoded_times([row])
    capture.mark(split)
    assert len(split) == 2 and not split[0].get("suspect") and split[1]["suspect"]


def test_four_distinct_and_twenty_letters():
    for hints in ("Abigail, Benedict, Caroline", "Abigail, Benedict, Caroline, Caroline",
                  "Amelia, Bennett, Carmen, D"):
        if hints.endswith(", D"):
            assert hall.hint_echo(cue(hints), hints)
        else:
            assert not hall.hint_echo(cue(hints), hints)
    assert not hall.hint_echo(cue(NAMES), "Other, " + NAMES)
    assert not hall.hint_echo(cue(NAMES, .95), NAMES)
    assert hall.hint_echo(cue("Ámelia,  Bennett, Carmen, Dimitri."), "A\u0301melia, Bennett, Carmen, Dimitri")
