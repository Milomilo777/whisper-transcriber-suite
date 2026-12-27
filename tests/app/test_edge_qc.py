import json
import pytest
from core import subtitle_qc as q


def cue(lengths, token="word"):
    words = []
    pos = 10000
    for length in lengths:
        words.append(dict(start=pos/1000, end=(pos+length)/1000, word=token))
        pos += length
    return dict(start=10, end=pos/1000, text=" ".join([token]*len(words)), words=words)


def edge(row):
    return [i for i in q.check_segments([row]) if i.code in ("collapsed_tail", "stretched_word")]


@pytest.mark.parametrize("token", ["word", "می‌گوید", "يقول", "文字", "ภาษา", "việt"])
def test_edges(token):
    row = cue([2010, 300, 400, 0, 0], token)
    before = json.dumps(row)
    issue, = edge(row)
    assert issue.code == "collapsed_tail" and issue.seek == 12.46
    assert json.dumps(row) == before
    row["words"].append(dict(word="!", start=row["end"], end=row["end"]))
    row["text"] += "!"
    assert edge(row)
    row["text"] += "x"
    assert not edge(row)
    assert edge(cue([300]*4+[2001], token))[0].seek == 10.95
    assert edge(cue([2100]+[300]*4, token))[0].seek == 9.75
    for lengths in ([100, 200, 200, 1200, 1300, 2200], [300, 0, 0, 300, 300], [2000]+[400]*4, [2500]+[1000]*4,
                    [300, 300, 0, 0, 0], [300]*2+[2500]+[300]*2, [300]*3+[3000]):
        assert not edge(cue(lengths, token))


def test_instant_priority():
    assert [i.code for i in q.check_segments([cue([400]*3+[0]*4)]) if "tail" in i.code or "instant" in i.code] == ["instant_words"]


def test_unseekable_word():
    row = cue([300]*3+[0, 0])
    for w in row["words"][-2:]:
        w["start"] = w["end"] = 1e306
    row["end"] = 1e307
    assert edge(row)[0].seek is None


def test_edge_selection_keeps_seek():
    from unittest.mock import Mock
    from app.dialogs import transcript_viewer as tv
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [cue([300]*3+[0, 0])]
    v._qc_issues = edge(v.segments[0])
    v._ear = v._reselected = None
    for name in ("tree", "_qc_tree", "_qc_detail_var", "_qc_preview_var", "_qc_apply_break_btn",
                 "_show_cue_list", "_seek_to", "_set_active_segment", "_show_flag_reason", "_show_line_text"):
        setattr(v, name, Mock())
    v._qc_tree.selection.return_value = v.tree.selection.return_value = ("0",)
    v.tree.focus.return_value = "0"
    v._on_qc_select(None)
    v._on_segment_select(None)
    v._seek_to.assert_called_once_with(10.65)
    v._qc_restored = "0"
    v._on_qc_select(None)
    v._seek_to.assert_called_once()
