from types import SimpleNamespace

import pytest

from app.dialogs import timed_words as tw


def cue(t, label):
    return dict(start=t, end=t+1, text=label, words=[dict(start=t, end=t+1, word=label)])


@pytest.mark.parametrize("token", ["می‌گوید", "نعم", "你好", "ไทย", "đúng", "um"])
def test_edges(token):
    rows = [cue(3599, token), cue(3600.2, token), cue(3601.401, "OK.")]
    result = tw.regroup(rows, "en")
    assert [len(r["words"]) for r in result] == [2, 1]
    for gap in (1.999, 2):
        a, b = cue(0, token), cue(1+gap, token)
        combined = tw.ops.join_viewer_cues(a, b)
        parts = tw.regroup([combined, cue(6, "end")], "en")
        assert len(parts) == (3 if gap == 2 else 2)
        if gap == 2:
            assert parts[0]["end"] == 1 and parts[1]["start"] == 3


@pytest.mark.parametrize("patch", [dict(speaker="A"), dict(language="fa"), dict(id=12), dict(marked=True),
                                  dict(suspect=True), dict(translation="yes"), dict(text="x\ny")])
def test_block(patch):
    with pytest.raises(ValueError):
        tw.regroup([cue(0, "a"), {**cue(1, "b"), **patch}], "en")


def test_stop_and_number():
    a, b = cue(0, "3."), cue(3, "14")
    row = dict(start=0, end=4, text="3.14", words=a["words"] + b["words"])
    rows = [row, cue(5, "Really?"), cue(6, "Yes")]
    assert tw.regroup(rows, "en") == rows


def test_preview(monkeypatch):
    rows = [cue(i, "ok") for i in range(4)]
    edits = []
    viewer = SimpleNamespace(segments=rows, filtered_indices=list(range(4)), _closing=False,
                             _apply_edit=lambda result, label: edits.append(result))
    for answer in (False, True):
        monkeypatch.setattr(tw.messagebox, "askyesno", lambda *a, **kw: answer)
        tw.preview(viewer, rows, [1, 2], "en")
        assert len(edits) == int(answer)
    assert edits[0][0] is rows[0] and edits[0][-1] is rows[-1]


def test_wrapped_output_still_exports():
    result = tw.regroup([cue(0, "中"*13), cue(1, "文"*17)], "zh")
    assert len(tw.render(result).splitlines()) == 3
    assert tw.render(result, srt=True).count(b"-->") == 2


def test_id_zero_and_stale_selection(monkeypatch):
    rows = [dict(cue(i, "ok"), id=0) for i in range(2)]
    with pytest.raises(ValueError):
        tw.regroup(rows, "en")
    rows = [cue(i, "ok") for i in range(2)]
    viewer = SimpleNamespace(segments=rows, filtered_indices=[0, 1], _closing=False)

    def refresh(*args, **kwargs):
        viewer.segments = rows[:]
        return True

    monkeypatch.setattr(tw.messagebox, "askyesno", refresh)
    tw.preview(viewer, rows, [0, 1], "en")
    assert viewer.segments is not rows and viewer.segments == rows


def test_different_speakers_across_pause():
    with pytest.raises(ValueError):
        tw.regroup([cue(0, "yes"), dict(cue(4, "no"), speaker="B")], "en")
