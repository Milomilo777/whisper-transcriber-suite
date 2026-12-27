import pytest

from app.dialogs import timed_words as tw


def single(text, end):
    return [dict(text=text, start=0, end=end, words=[dict(word=text, start=0, end=end)])]


@pytest.mark.parametrize("text", [" yes! ", " می‌گوید ", "字", "نعم", "ไทย", "đúng", "a\nb"])
def test_limits(text):
    assert tw.render(single(text, .05), srt=True).decode().splitlines()[2:] == text.strip().splitlines()
    for duration in (.049, .0499, 0, float("nan")):
        with pytest.raises(ValueError):
            tw.render(single(text, duration), srt=True)


def test_invalid():
    for patch in (dict(words=[None]), dict(translation="hello"), dict(text="x")):
        with pytest.raises(ValueError):
            tw.render([{**single("y", 1)[0], **patch}], srt=True)


def test_empty_display_and_decimal_edge():
    with pytest.raises(ValueError):
        tw.render(single("\u200c", 1), srt=True)
    rows = single("ok", .15)
    rows[0]["words"][0]["start"] = .1
    assert b"00:00:00,100 --> 00:00:00,150" in tw.render(rows, srt=True)


def test_rounded_below_limit():
    rows = single("ok", .5015)
    rows[0]["words"][0]["start"] = .4515
    with pytest.raises(ValueError):
        tw.render(rows, srt=True)
