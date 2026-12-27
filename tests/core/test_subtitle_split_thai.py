import pytest

from core.subtitle_split import _cuts, split_long_cues


def test_unspaced_thai_needs_matching_word_times():
    tokens = "เรา ไป หา แม่ ที่ บ้าน แล้ว ไป หา เพื่อน".split() * 5
    words = [dict(word=w, start=i / 2, end=(i + 1) / 2) for i, w in enumerate(tokens)]
    row = dict(start=0, end=25, text="".join(tokens), words=words)
    result = split_long_cues([row], "th")
    assert len(result.segments) == 4 and result.estimated == 0
    assert "".join(p["text"] for p in result.segments) == row["text"]
    assert [w for p in result.segments for w in p["words"]] == words
    for p in result.segments:
        assert p["text"] == "".join(w["word"] for w in p["words"])
        assert (p["start"], p["end"]) == (p["words"][0]["start"], p["words"][-1]["end"])

    edited = dict(row, text=row["text"] + "เรา")
    assert split_long_cues([edited], "th").segments == [edited]


@pytest.mark.parametrize("pair", ["ไป", "กา", "กิ", "กx", "xก"])
def test_thai_edges_exclude_attached_vowels_and_mixed_scripts(pair):
    assert not any(_cuts(pair, {1: ()}))
