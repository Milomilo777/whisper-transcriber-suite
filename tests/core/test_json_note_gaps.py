import json

from core import convert


def test_json_note_gaps():
    rows = [dict(text="你好"), dict(text="می‌روم"), dict(start=1, end=2, text="a"),
            dict(text="note"), dict(start=2.25, end=3, text="b"),
            dict(text="no room"), dict(start=3, end=4, text="c")]
    cues = convert._parse_json(json.dumps(rows), "a.json")
    assert [(r["start"], r["end"]) for r in cues] == [
        (0, .5), (.5, 1), (1, 2), (2, 2.25), (2.25, 3), (4, 5), (3, 4)]
    assert convert._parse_json('[{"text":"plain"}]', "a.json")[0]["start"] == 0


def test_deferred_note_leaves_room_for_closing_note():
    rows = [dict(start=0, end=1, text="first"), dict(text="می‌روم"),
            dict(start=1, end=2, text="second"), dict(text="再见")]
    cues = convert._parse_json(json.dumps(rows), "a.json")
    assert [(r["start"], r["end"]) for r in cues] == [(0, 1), (2, 3), (1, 2), (3, 4)]
