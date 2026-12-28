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


def test_a_segment_with_a_new_clock_is_shown_whole(tmp_path):
    path, opened = saved(tmp_path, [row(TEXTS[0][1].split(), " ")], "en")
    scan = ve.scan_exports(str(path), opened, None)
    opened[0].update(start=100., end=110.)
    save(path, opened, scan)
    (cue,), _ = words_of(path, "srt")
    assert (cue["start"], cue["end"], cue["text"]) == (100., 110., opened[0]["text"])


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
