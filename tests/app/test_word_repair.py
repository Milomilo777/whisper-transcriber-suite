import pytest

from core import segment_ops, subtitle_qc
from core.convert import _parse_json
from core.writers.json_writer import write


def cue(text="one"):
    labels = ["a", text, "b", "c", "d"]
    return dict(start=0, end=2, text=" ".join(labels), words=[
        dict(word=t, start=i/5, end=(i+1)/5, probability=.8) for i, t in enumerate(labels)])


@pytest.mark.parametrize("text", ["می‌گوید", "نعم", "好", "ที่", "Việt", "one"])
def test_repair(text):
    row = cue(text)
    del row["words"][1]["end"]
    fixed = segment_ops.repair_word_times(row)
    assert fixed["words"][1] == dict(word=text, start=.2, end=.4, timing_estimated=True)
    assert "end" not in row["words"][1]
    loaded, = _parse_json(write([fixed]), "test.json")
    assert any(i.code == "estimated_word" for i in subtitle_qc.check_segments([loaded]))
    assert segment_ops.repair_word_times(loaded) is None
    del loaded["words"][2]["start"]
    assert segment_ops.repair_word_times(loaded) is None


def test_overlap():
    row = cue()
    words = row["words"]
    assert segment_ops.repair_word_times(row) is None
    words[1]["end"] = .48
    fixed = segment_ops.repair_word_times(row)
    assert fixed["words"][1]["end"] == fixed["words"][2]["start"] == .44
    assert fixed["words"][2]["timing_estimated"]
    words[1]["end"] = .481
    assert segment_ops.repair_word_times(row) is None

@pytest.mark.parametrize("damage", ["speaker", "translation", "outer", "long", "stale", "second",
                                    "nan", "zero", "reversed", "outside", "short", "anchors"])
def test_reject(damage):
    row = cue("می‌گوید")
    w = row["words"]
    del w[1]["end"]
    if damage == "speaker":
        w[0]["speaker"], w[1]["speaker"] = "A", "B"
    elif damage == "translation":
        row["translation"] = "你好"
    elif damage == "outer":
        w[1]["end"] = .4
        del w[0]["start"]
    elif damage == "long":
        for item in w[2:]:
            item["start"] += .8
            item["end"] += .8
    elif damage == "stale":
        row["text"] = row["text"].replace("‌", "")
    elif damage == "second":
        del w[3]["start"]
    elif damage == "nan":
        w[0]["start"] = float("nan")
    elif damage == "zero":
        w[1]["end"] = 0
    elif damage == "reversed":
        w[4]["end"] = .7
    elif damage == "outside":
        w[4]["end"] = 2.1
    elif damage == "short":
        w[1]["start"] = .39
    else:
        del w[3:]
        row["text"] = "a می‌گوید b"
    assert segment_ops.repair_word_times(row) is None


def test_confirmation(monkeypatch):
    from app.dialogs import transcript_viewer as tv
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    row = cue()
    del row["words"][2]["start"]
    v.segments = [row]
    selected = [0]
    v._selected_lines = lambda: selected
    v._closing = False
    history = segment_ops.History(v.segments)
    def apply(rows, title):
        history.push(rows, title)
        v.segments = rows
        return True
    v._apply_edit = apply
    v._refresh_quality = lambda: None
    v.segments.append(dict(start=.2, end=.5, speaker="other"))
    assert v._word_preview() is None
    v.segments.pop()
    for answer in ("cancel", "stale", "yes"):
        def ask(title, prompt, **kwargs):
            assert "?" in prompt and "→" in prompt
            if answer == "stale":
                selected.clear()
            return answer != "cancel"
        monkeypatch.setattr(tv.messagebox, "askyesno", ask)
        v._repair_word_timing()
        if answer != "yes":
            assert not history.can_undo
            selected[:] = [0]
    assert v.segments[0]["words"][2]["start"] == .4
    v._repair_word_timing()
    assert history.undo() == [row] and not history.can_undo


def test_no_punctuation_anchor():
    row = cue("!")
    del row["words"][1]["end"]
    assert segment_ops.repair_word_times(row) is None
