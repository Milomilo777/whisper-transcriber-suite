"""Coverage and stability of local speaker labels."""

import json
import math
import random

import pytest

from core.diarization import DiarSegment as Turn, assign_speakers_to_segments as assign


@pytest.mark.parametrize("turns,winner", [
    ([(1, 1.4, "A"), (.4, 1, "B"), (0, .4, "A")], "A"),
    ([(0, .4, "A"), (.1, .4, "A"), (.4, 1, "B")], "B"),
    ([(0, .4, "A"), (.2, .6, "A"), (.7, 1.4, "B")], "B"),
    ([(0, .4, "A"), (.4, .8, "A"), (1, 1.8, "B")], "B"),
    ([(1, 2, "B"), (0, 1, "A")], "B"),
    ([(0, .5, "A"), (1, 1.5000005, "A"), (0, 1, "B")], "B"),
    ([(0, .5, "A"), (1, 1.500002, "A"), (0, 1, "B")], "A"),
    ([(0, math.inf, "A"), (math.nan, 2, "A"), (1, 2, "B")], "B"),
    ([(-1, 0, "A"), (2, 3, "B"), (1, 1, "B")], "old"),
])
def test_coverage(turns, winner):
    cue = dict(start=0, end=2, text="می‌روم 中文", words=[{"word": "test"}], speaker="old")
    expected = json.loads(json.dumps(cue))
    expected["speaker"] = winner
    cues = [cue]
    assert assign(cues, [Turn(*t) for t in turns]) is cues
    assert cues[0] is cue and cue == expected


def test_invalid_cues():
    cues = [{"end": 2}, {"start": -math.inf, "end": 2}, {"start": 0, "end": math.nan},
            {"start": 0, "end": math.inf}, {"start": 0, "end": 10**400}]
    assert all("speaker" not in c for c in assign(cues, [Turn(0, 2, "A")]))


def test_random_integer_coverage():
    rng = random.Random(270)
    for _ in range(100):
        turns = [Turn(a, a + rng.randrange(1, 15), rng.choice("ABC"))
                 for a in rng.choices(range(100), k=30)]
        cues = [dict(start=a, end=a + rng.randrange(1, 30))
                for a in rng.choices(range(120), k=100)]
        expected = []
        for cue in cues:
            ticks = {label: set() for label in "ABC"}
            best = {}
            for i, t in enumerate(turns):
                overlap = range(max(cue["start"], t.start), min(cue["end"], t.end))
                if overlap:
                    ticks[t.speaker].update(overlap)
                    best[t.speaker] = max(best.get(t.speaker, (0, 0)), (len(overlap), -i))
            expected.append(max(best, key=lambda k: (len(ticks[k]), best[k]), default=None))
        assert [c.get("speaker") for c in assign(cues, turns)] == expected


def test_long_interview_replay():
    turns = [Turn(0, 30000, "A")] + [Turn(i, i + 1, "B") for i in range(0, 30000, 3)]
    cues = [dict(start=i, end=i + 2) for i in range(0, 30000, 3)]
    first = json.dumps(assign(cues, turns))
    assert all(c["speaker"] == "A" for c in cues)
    assert json.dumps(assign(json.loads(first), turns)) == first

def test_one_microsecond_boundary():
    turns = [Turn(0, .5, "A"), Turn(2, 2.500001, "A"), Turn(0, 1, "B")]
    assert assign([dict(start=0, end=3)], turns)[0]["speaker"] == "B"


def test_invalid_turns_do_not_hide_valid_speech():
    turns = [Turn(0, 10**400, "A"), Turn(0, 1, "B")]
    assert assign([dict(start=0, end=1)], turns)[0]["speaker"] == "B"


def test_adjacent_turn_ties():
    turns = [Turn(i, i + 1, "B") for i in range(3000)] + [Turn(0, 3000, "A")]
    cues = [dict(start=i, end=i + 1) for i in range(3000)]
    assert all(c["speaker"] == "B" for c in assign(cues, turns))


def test_accumulated_microsecond_boundary():
    turns = [Turn(10, 10.4, "A"), Turn(10.6, 11, "A"),
             Turn(11.2, 11.600001, "A"), Turn(10, 11.2, "B")]
    assert assign([dict(start=10, end=13)], turns)[0]["speaker"] == "B"
