"""Save in the viewer must reach the subtitles that transcription divided into short cues."""
import json
from copy import deepcopy

import pytest
from hypothesis import given, settings, strategies as st

from app.dialogs import viewer_exports as ve
from core import subtitle_split, transcriber as tr

FORMATS = ["srt", "vtt", "ass"]
TEXTS = [
    ("en", "we went to the market in the morning, and then we came home again before the rain", " "),
    ("fa", "صبح به بازار رفتیم و بعد از آن پیش از باران دوباره به خانه برگشتیم چون هوا سرد بود", " "),
    ("ar", "ذهبنا إلى السوق في الصباح ثم عدنا إلى البيت مرة أخرى قبل أن يبدأ المطر الغزير", " "),
    ("zh", "我们 今天 早上 一起 去 市场 买 东西 然后 我们 又 回到 家里 吃饭 休息 聊天 非常 开心", ""),
]


def row(tokens, sep, start=0., step=.5, private=False, **extra):
    words = [dict(word=w, start=start + i * step, end=start + (i + .9) * step) for i, w in enumerate(tokens)]
    pad = .3 if private else 0.  # the window is longer than its speech
    return dict(start=max(0., start - pad), end=words[-1]["end"] + pad, text=sep.join(tokens),
                **{"_subtitle_words" if private else "words": words}, **extra)


def saved(tmp_path, rows, lang):
    base = tmp_path / "گفتگو"
    tr._write_outputs(str(base), deepcopy(rows), str(base) + ".wav", [*FORMATS, "json"], lang=lang)
    path = base.with_suffix(".json")
    return path, json.loads(path.read_text("utf8"))


def save(path, rows, scan):
    path.write_bytes(ve.render_bytes("json", rows, ""))
    return ve.update_exports(str(path), ve.segments_from_json(path.read_text("utf8")), scan)


def words_of(path, fmt):
    from core.convert import _parse_bytes

    cues = _parse_bytes(path.with_suffix("." + fmt).read_bytes(), "x." + fmt, keep_lines=True)
    return cues, "".join("".join(c["text"].split()).removeprefix("Ann:") for c in cues)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("speaker", [{}, {"speaker": "Ann"}])
@pytest.mark.parametrize("lang,text,sep", TEXTS)
def test_a_correction_reaches_every_divided_subtitle(tmp_path, lang, text, sep, speaker, private):
    tokens = text.split()
    rows = [row(tokens, sep, 1., private=private, **speaker), row(tokens[:3], sep, 40., private=private, **speaker),
            row(tokens[::-1], sep, 50., private=private, **speaker)]
    path, opened = saved(tmp_path, rows, lang)
    files = {str(path.with_suffix("." + f)) for f in FORMATS}
    before = {f: words_of(path, f)[0] for f in FORMATS}
    assert all(len(cues) > 4 for cues in before.values())
    scan = ve.scan_exports(str(path), opened, None)
    assert files <= set(scan.synced)

    untouched = {f: path.with_suffix("." + f).read_bytes() for f in FORMATS}
    assert set(save(path, opened, scan).updated) == files
    assert untouched == {f: path.with_suffix("." + f).read_bytes() for f in FORMATS}

    for word in ("X1", "longerword"):  # a second Save, too
        at = next(i for i, token in enumerate(tokens) if i > 1)
        tokens = [*tokens[:at], word, *tokens[at + 1:]]
        opened[0]["text"] = sep.join(tokens)
        report = save(path, opened, scan)
        assert set(report.updated) == files and not report.stale
        for f in FORMATS:
            cues, ink = words_of(path, f)
            assert ink == "".join("".join(r["text"].split()) for r in opened)
            assert [(c["start"], c["end"]) for c in cues] == [(c["start"], c["end"]) for c in before[f]]
    # The next opening knows its own files as well.
    assert files <= set(ve.scan_exports(str(path), opened, None).synced)


def test_a_subtitle_with_other_words_is_left_alone(tmp_path):
    path, opened = saved(tmp_path, [row(TEXTS[0][1].split(), " ")], "en")
    srt = path.with_suffix(".srt")
    srt.write_bytes(srt.read_bytes().replace(b"market", b"garden"))
    theirs = srt.read_bytes()
    scan = ve.scan_exports(str(path), opened, None)
    opened[0]["text"] = opened[0]["text"].replace("rain", "snow")
    assert save(path, opened, scan).stale == [str(srt)]
    assert srt.read_bytes() == theirs


def test_a_segment_moved_far_away_is_shown_whole(tmp_path):
    path, opened = saved(tmp_path, [row(TEXTS[0][1].split(), " ")], "en")
    scan = ve.scan_exports(str(path), opened, None)
    opened[0].update(start=100., end=103.)
    save(path, opened, scan)
    (cue,), _ = words_of(path, "srt")
    assert (cue["start"], cue["end"], " ".join(cue["text"].split())) == (100., 103., opened[0]["text"])


@pytest.mark.parametrize("private", [False, True])
def test_cues_follow_the_clock_of_their_segment(tmp_path, private):
    path, opened = saved(tmp_path, [row(TEXTS[1][1].split(), " ", 1., private=private)], "fa")
    before = {f: [(c["start"], c["end"], c["text"]) for c in words_of(path, f)[0]] for f in FORMATS}
    scan = ve.scan_exports(str(path), opened, None)
    opened[0]["end"] += .1
    save(path, opened, scan)
    for f in FORMATS:
        cues = [(c["start"], c["end"], c["text"]) for c in words_of(path, f)[0]]
        assert cues[:-1] == before[f][:-1] and cues[-1][::2] == before[f][-1][::2]
    for key in ("start", "end"):
        opened[0][key] += 20.
    for w in opened[0].get("words", []):
        w["start"], w["end"] = w["start"] + 20., w["end"] + 20.
    assert len(save(path, opened, scan).updated) == 3
    for f in FORMATS:
        moved = [(c["start"], c["text"]) for c in words_of(path, f)[0]]
        assert [t for _, t in moved] == [t for *_, t in before[f]]
        assert [a for a, _ in moved] == pytest.approx([a + 20. for a, *_ in before[f]], abs=.011)
    assert len(ve.scan_exports(str(path), opened, None).synced) == 3


def test_a_segment_split_in_the_viewer_keeps_its_cues(tmp_path):
    tokens = TEXTS[0][1].split() * 2
    path, opened = saved(tmp_path, [row(tokens, " ")], "en")
    before = words_of(path, "srt")[0]
    scan = ve.scan_exports(str(path), opened, None)
    at = len(before) // 2
    first = " ".join(" ".join(c["text"].split()) for c in before[:at])
    whole, words = opened[0], opened[0]["words"]
    n = len(first.split())
    halves = [dict(whole, end=before[at - 1]["end"], text=first, words=words[:n]),
              dict(whole, start=before[at]["start"], text=whole["text"][len(first) + 1:], words=words[n:])]
    save(path, halves, scan)
    assert words_of(path, "srt")[0] == before


def test_a_persons_own_timing_outlives_a_correction(tmp_path):
    path, opened = saved(tmp_path, [row(TEXTS[0][1].split(), " ")], "en")
    srt = path.with_suffix(".srt")
    cue = words_of(path, "srt")[0][0]
    from core.writers.base import fmt_srt_time

    stamp = fmt_srt_time(cue["end"] - .4).encode()
    srt.write_bytes(srt.read_bytes().replace(b"--> " + fmt_srt_time(cue["end"]).encode(), b"--> " + stamp, 1))
    scan = ve.scan_exports(str(path), opened, None)
    opened[0]["text"] = opened[0]["text"].replace("rain", "snow")
    opened[0]["end"] += .1
    save(path, opened, scan)
    assert b"--> " + stamp in srt.read_bytes() and b"snow" in srt.read_bytes()


@pytest.mark.parametrize("text,marks", [
    ("我们 今天 早上 一起 去 市场 买 新的 iPhone 然后 我们 又 回到 家里 吃饭 休息 聊天", "。，s"),
    ("私 たち は 今日 の 朝 市場 へ 行き まし た それから 家 に 帰り とても 楽しかっ た です", "。、"),
    ("เรา ไป ตลาด ตอน เช้า แล้ว กลับ บ้าน ฝน หนัก มาก เพราะ อากาศ เย็น วัน นี้ ดี มาก", "่้"),
])
def test_a_mark_typed_at_a_division_stays_with_the_cue_before(tmp_path, text, marks):
    lang = {"。，s": "zh", "。、": "ja"}.get(marks, "th")
    path, opened = saved(tmp_path, [row(text.split() * 2, "", 1.)], lang)
    whole, before = opened[0]["text"], words_of(path, "srt")[0]
    assert len(before) > 1
    at = 0
    for cue in before[:-1]:
        at += len("".join(cue["text"].split()))
        for mark in marks:
            if mark == "s" and not whole[at - 1].isascii():
                continue
            scan = ve.scan_exports(str(path), opened, None)
            old = {f: path.with_suffix("." + f).read_bytes() for f in FORMATS}
            save(path, [dict(opened[0], text=whole[:at] + mark + whole[at:])], scan)
            for f in FORMATS:
                assert not any(c["text"].startswith(mark) for c in words_of(path, f)[0])
                path.with_suffix("." + f).write_bytes(old[f])


@pytest.mark.parametrize("odd", ["-->", "<i>x</i>", "<b>", "a\\b", "&amp;", "a\x07b"])
def test_text_a_format_writes_differently(tmp_path, odd):
    tokens = TEXTS[0][1].split()
    path, opened = saved(tmp_path, [row([*tokens[:4], odd, *tokens[4:]], " ")], "en")
    assert len(ve.scan_exports(str(path), opened, None).synced) == 3


def test_a_very_long_segment(tmp_path):
    path, opened = saved(tmp_path, [row(TEXTS[0][1].split() * 80, " ", step=.4)], "en")
    scan = ve.scan_exports(str(path), opened, None)
    count = len(words_of(path, "srt")[0])
    opened[0]["text"] = opened[0]["text"].replace("rain", "snow")
    assert len(save(path, opened, scan).updated) == 3
    assert len(words_of(path, "srt")[0]) == count


TOKEN = st.text(st.sampled_from("abcdeآبپته我们.,"), min_size=1, max_size=7)


@settings(max_examples=150, deadline=None)
@given(old=st.lists(TOKEN, min_size=6, max_size=30), new=st.lists(TOKEN, min_size=1, max_size=30),
       keep=st.integers(0, 30), data=st.data())
def test_no_correction_loses_or_moves_a_character(old, new, keep, data):
    cuts = sorted(data.draw(st.sets(st.integers(1, len(old) - 1), max_size=5)))
    edges = [0, *cuts, len(old)]
    cues = [dict(start=float(a), end=b - .25, text=" ".join(old[a:b])) for a, b in zip(edges, edges[1:])]
    segment = dict(start=0., end=float(len(old)), text=" ".join(old))
    layout = subtitle_split.read_layout([segment], cues)
    assert subtitle_split.apply_layout([segment], layout)[0] == cues
    edited = dict(segment, text=" ".join(old[:keep] + new + old[keep + 1:]))
    rows, _ = subtitle_split.apply_layout([edited], layout)
    assert " ".join(" ".join(r["text"].split()) for r in rows) == edited["text"]
    clocks = [t for r in rows for t in (r["start"], r["end"])]
    assert clocks == sorted(clocks) and clocks[0] == 0. and clocks[-1] == cues[-1]["end"]
