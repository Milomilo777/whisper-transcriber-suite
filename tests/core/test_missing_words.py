"""A review suggestion is never itself a transcript edit."""
import pytest

from core import missing_words as mw


def cue(a, b, text="متن", **kw):
    return dict(start=a, end=b, text=text, **kw)


def test_edges_and_overlap():
    cues = [cue(2, 6), cue(3, 4), cue(9, 10)]
    assert list(mw.gaps(cues, 12)) == [(0, 2), (6, 9), (10, 12)]
    assert list(mw.gaps([cue(0, 8), cue(4, 12)], 12)) == []
    assert list(mw.gaps([], 12)) == [(0, 12)]


def test_two_hours():
    rows = [cue(i, i + 1.5) for i in range(0, 7200, 2)]
    assert not list(mw.gaps(rows, 7200))
    gaps = list(mw.gaps([], 7200))
    assert gaps[0][0] == 0 and gaps[-1][1] == 7200
    assert all(0 < b-a <= 30 for a, b in gaps)
    assert all(a[1] == b[0] for a, b in zip(gaps, gaps[1:]))


@pytest.mark.parametrize("text", ["می‌روم", "عَرَبِيّ", "中文", "ไทย", "Tiếng Việt", "hello"])
def test_accepted_edit(text):
    rows = [cue(1, 3, "old", speaker="A", words=[{"word": "old"}]), cue(5, 7)]
    changed = mw.revise(rows, 0, 1, 3, text, 0)
    assert changed[0] == cue(1, 3, text, speaker="A")
    assert changed[1] is rows[1] and rows[0]["words"]
    added = mw.revise(changed, None, 3, 5, text, 0)
    assert [r["text"] for r in added] == [text, text, "متن"]
    assert mw.revise(rows, 0, 1, 3, "old", 0) is rows


@pytest.mark.parametrize("a,b", [(0, 1.01), (2, 6), (0, 0), (-1, 0), (3, float("nan"))])
def test_never_cover_another_cue(a, b):
    with pytest.raises(ValueError):
        mw.revise([cue(1, 3)], None, a, b, "声", 0)
    assert mw.revise([cue(1, 3)], None, 3, 5, "声", 0)[1]["text"] == "声"


class Decoder:
    def __init__(self, language="en", confidence=.95, text="Hello"):
        self.language, self.confidence, self.text = language, confidence, text

    def detect_language(self, samples):
        return self.language, self.confidence, [(self.language, self.confidence)]

    def transcribe(self, samples, **kwargs):
        assert kwargs["language"] == self.language
        return [type("Segment", (), {"text": self.text})], None


def test_voice_before_gap_proposal():
    def gap(samples, decoder):
        return mw.propose(None, 0, 3, [1], decoder, [], ["ja", "en"],
                          lambda *a, **kw: [dict(start=0, end=samples)])
    assert gap(12799, Decoder()) is None
    assert gap(12800, Decoder())["text"] == "Hello"
    assert gap(16000, None)["text"] == ""
    assert gap(16000, Decoder(text="bye bye bye bye"))["text"] == ""


def test_mismatch_and_same_script():
    def check(language, confidence=.95, doubt=False):
        return mw.propose(0, 0, 4, [1], Decoder(language, confidence),
                          [cue(0, 4, language="fa", doubt=doubt)], ["fa", "en"], None)
    assert check("en")["text"] == "Hello"
    assert not check("en", .64)
    assert not check("fa")
    assert not check("ar")
    assert not check("fa", doubt=True)


def test_stream_across_batch_and_clipped_tail():
    rows = [cue(1, 269), cue(270.5, 272)]
    pieces = [(i, a, b, len(pcm)) for i, a, b, pcm in mw._pieces(rows, iter([274 * 16000]))]
    assert pieces == [(None, 0, 1, 16000), (None, 269, 270.5, 24000),
                      (1, 270.5, 272, 24000), (None, 272, 274, 32000)]


def test_vad_bounds_and_language():
    item = mw.propose(None, 0, 25, [1], Decoder(), [], ["ja", "en"],
                      lambda *a, **kw: [dict(start=23*16000, end=24*16000)])
    assert 22 <= item["start"] <= 23 and 24 <= item["end"] <= 25
    rows = [cue(1, 3, language="fa")]
    assert mw.revise(rows, 0, 1, 3, "Hello", 1, "en")[0]["language"] == "en"
    assert rows[0]["language"] == "fa"
    assert list(mw.gaps([cue(61, 65)], 90, 60)) == [(60, 61), (65, 90)]


def test_decode_only_playable_interval():
    class Bounded(Decoder):
        def detect_language(self, samples):
            assert len(samples) == 22400
            return super().detect_language(samples)
    assert mw.propose(None, 5, 10, range(80000), Bounded(), [], [], lambda *a, **kw: [
        dict(start=32000, end=48000)])["text"]
