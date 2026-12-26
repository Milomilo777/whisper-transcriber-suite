"""Keep a word on its speaker's side even when only the words are labelled."""
import json

import pytest

from core import reread
from core.writers import json_writer


@pytest.mark.parametrize("left,right,unknown,a,b", [
    ("yes", "indeed", "unknown", "A", "B"),
    ("می‌روم", "باشه", "نمی‌دانم", "علی", "سارا"),
    ("大家", "学习", "你好", "甲", "乙"),
])
def test_word_speakers_at_selection_cut(left, right, unknown, a, b):
    rows = [dict(start=i, end=i+1, text=text,
                 words=[dict(start=i, end=i+1, word=text, speaker=label)])
            for i, (text, label) in enumerate([(left, a), (right, b)])]
    rows = json.loads(json_writer.write(rows, preserve_metadata=True))
    for indices in ([0, 1], [0], [1]):
        part = reread.Selection(rows, indices)
        for start, end in [(1., 1.), (.9, 1.1)]:
            preview = part.preview([(.1, .7, left), (start, end, " " + unknown), (1.2, 1.8, " " + right)])
            assert all(line.uncertain and not line.text for line in preview)
            saved = json.loads(json_writer.write(part.replace(rows, preview), preserve_metadata=True))
            assert saved == [dict(row, marked=True) if i in indices else row for i, row in enumerate(rows)]

    # Clear ownership by text still wins. Away from the cut, timing is enough.
    words = [(1., 1., left), (1.2, 1.2, unknown)]
    both = reread.Selection(rows, [0, 1])
    resolved = both.preview(words)
    assert [line.text for line in resolved] == [left, unknown]
    assert [line.words[0]["speaker"] for line in resolved] == [a, b]

    # One speaker on both sides, whether identified on the cue or the words.
    rows[1]["words"][0]["speaker"] = a
    for cue in (None, a):
        rows[0]["speaker"] = cue
        preview = both.preview([(1., 1., unknown)])
        assert not any(line.uncertain for line in preview)
        assert preview[1].text == unknown and preview[1].words[0]["speaker"] == a


def test_conflicting_word_speakers_do_not_resolve_an_unknown_cut():
    rows = [dict(start=0, end=1, text="oh yes", words=[
                dict(word="oh", speaker="A"), dict(word=" yes", speaker="B")]),
            dict(start=1, end=2, text="indeed", words=[dict(word="indeed", speaker="B")])]
    part = reread.Selection(rows, [1])
    assert part.preview([(1., 1., "unknown")])[0].uncertain
