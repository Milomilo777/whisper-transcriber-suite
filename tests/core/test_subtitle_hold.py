from core.subtitle_qc import limits_for_language


def test_hold():
    from core.subtitle_hold import extensions
    def plan(next_start=2, language="en", media=None, **fields):
        rows = [dict(dict(start=0, end=.5, text="سلام"), **fields),
                dict(start=next_start, end=3, text="last")]
        return extensions(rows, limits_for_language(language), media)
    assert plan() == {0: .7}
    assert plan(.582) == plan(.583) == {}
    assert plan(.584) == {0: .501}
    assert plan(media=.6109) == {0: .61}
    assert plan(end=.9) == {}
    assert plan(end=.9, speaker="Long speaker name") == {0: 1.1}
    assert plan(end=.9, language="zh", text="一二三四五六七八九") == {0: 1}
    for fields in (dict(words=[{}]), dict(translation="a"), dict(recognized_text="b"),
                   dict(start=3), dict(end=float("nan")), dict(words=[dict(word="سلام", start=0, end=.6)])):
        assert plan(**fields) == {}
    assert plan(.4) == {}
    from dataclasses import replace
    limits = replace(limits_for_language("en"), min_gap=0)
    rows = [dict(start=0, end=.5, text="hi"), dict(start=.584, end=2, text="last")]
    assert extensions(rows, limits, None) == {0: .501}
    rows.insert(0, dict(start=0, end=.2, text="also"))
    assert extensions(rows, limits, None) == {}


def test_exact_limit_after_extension():
    from core.subtitle_qc import check_segments
    for start, duration, text in [(150, 3.2, "a"*64), (1000, .833, "hi")]:
        for delta in (0, -.001):
            issues = check_segments([dict(start=start, end=round(start+duration+delta, 3), text=text)])
            assert any(x.code in ("reading_speed", "too_short") for x in issues) == (delta < 0)
