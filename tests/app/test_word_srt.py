from types import SimpleNamespace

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


def spoken(text, *times):
    names = text.split()
    return dict(text=text, start=times[0][0], end=times[-1][1],
                words=[dict(word=w, start=a, end=b) for w, (a, b) in zip(names, times, strict=True)])


def test_whisper_gives_some_words_no_length():
    row = spoken("in the middle of it", (17.05, 17.25), (17.25, 17.25), (17.25, 17.6), (17.6, 17.8), (17.9, 17.92))
    text = tw.render([row], srt=True).decode()
    assert [line for line in text.splitlines() if line.isalpha() or " " in line and "-->" not in line] == [
        "in", "the middle", "of it"]
    assert "00:00:17,250 --> 00:00:17,600" in text and "00:00:17,600 --> 00:00:17,920" in text
    table = tw.render([row]).decode().splitlines()
    assert len(table) == 6 and table[2].split("\t")[2:5] == ["17250", "17250", "'the"]


def test_an_instant_word_joins_the_nearer_side():
    row = spoken("می‌روم به خانه", (0, 1), (1.1, 1.1), (3, 4))
    assert "می‌روم به\n" in tw.render([row], srt=True).decode()
    row = dict(text="你好吗", start=0, end=2, words=[
        dict(word="你", start=0, end=0), dict(word="好", start=0, end=1), dict(word="吗", start=1, end=2)])
    assert "\n你好\n" in tw.render([row], srt=True).decode()


def test_a_word_that_sticks_out_of_a_trimmed_cue_does_not_refuse_the_file():
    row = spoken("the internet combines", (318.88, 319.3), (319.3, 320), (320, 321.2))
    row.update(start=319.04, end=321)
    text = tw.render([row], srt=True).decode()
    assert "00:05:19,040 --> 00:05:19,300\nthe\n" in text and "00:05:20,000 --> 00:05:21,000\ncombines" in text
    assert "\t318880\t319300\t'the" in tw.render([row]).decode()  # The table keeps what was measured.
    for broken in ("x", None, float("nan"), -1):
        row["words"][1] = dict(row["words"][1], start=broken)
        with pytest.raises(ValueError):
            tw.render([row])


def test_the_lack_of_word_times_is_said_before_a_name_is_asked(monkeypatch):
    said = []
    monkeypatch.setattr(tw, "notify", lambda _w, text, kind: said.append((text, kind)))
    monkeypatch.setattr(tw.filedialog, "asksaveasfilename", lambda **_k: pytest.fail("asked for a name"))
    viewer = SimpleNamespace(segments=[dict(start=0, end=1, text="hi")], json_path="a.json", _closing=False)
    tw.export(viewer, srt=True)
    assert said == [("Complete word times are needed.", "warning")]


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
