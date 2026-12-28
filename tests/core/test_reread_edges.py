"""Estimated cuts must not silently double or lose speech on a partial reread."""
import json

import pytest

from core.reread import Selection
from core.writers import json_writer


@pytest.mark.parametrize("left,right,chosen,reading", [
    ("recorded", "by Lord Byron.", 0, "recorded by Lord Byron."),
    ("kritischer", "zu werden durch die", 0, "kritischer zu werden."),
    ("von Blocks kann", "Schülerinnen", 1, "von Blocks, kann Schülerinnen"),
    ("او می‌رود", "خانه ما", 1, "میرود خانه ما"),
    ("سلطان مراکش", "شرد دارل", 1, "امراکش شرد دارل"),
    ("الجو حار", "جدا هنا", 1, "حار جدا هنا"),
    ("欢迎大家", "学习中文", 1, "大家学习中文"),
    ("สวัสดี", "ตอนเช้า", 0, "สวัสดีตอน"),
    ("in a", "hot and extremely bright climate", 0, "in a hot."),
    ("in a", "hot and extremely bright climate", 1, "extremely bright climate."),
    ("recorded by Lord Byron", "next", 0, "recorded"),
    ("欢迎大家", "学习中文", 1, "中文"),
])
def test_partial_read_keeps_uncertain_edge(left, right, chosen, reading):
    rows = [dict(start=0, end=1, text=left), dict(start=10, end=11, text=right)]
    part = Selection(rows, [chosen])
    preview = part.preview([(part.start + .1, part.end - .1, reading)])
    assert preview[0].uncertain and not preview[0].text
    revised = part.replace(rows, preview)
    assert revised[1 - chosen] is rows[1 - chosen]
    saved = json.loads(json_writer.write(revised, preserve_metadata=True))
    assert saved[chosen] == dict(rows[chosen], marked=True)


def test_keep_existing_repeat_and_allow_both_sides_to_move():
    rows = [dict(start=0, end=1, text="in a"),
            dict(start=10, end=11, text="hot and bright"),
            dict(start=11, end=12, text="bright sunlight")]
    words = [(.1, .9, "in a hot"), (10.1, 10.9, "and bright")]
    both = Selection(rows, [0, 1])
    assert [line.text for line in both.preview(words)] == ["in a hot", "and bright"]
    part = Selection(rows, [1])
    assert part.preview([(10.1, 10.9, "hot but bright")])[0].text == "hot but bright"
    assert part.preview([(10.1, 10.9, "hot and brighter")])[0].text == "hot and brighter"
    many = Selection(rows, [1, 2])
    preview = many.preview([(10.1, 10.9, "a hot and bright"), (11.1, 11.9, "bright light")])
    assert preview[0].uncertain and preview[1].text == "bright light"


@pytest.mark.parametrize("ending,extra", [
    ("bright climate.", [" It's", " going", " to", " be", " a", " great", " moment."]),
    ("راه می‌روم.", [" من", " اینجا", " به", " خانه", " بر", " می‌گردم", "."]),
])
def test_new_tail_with_collapsed_word_times_needs_review(ending, extra):
    rows = [dict(start=0, end=5, text=ending)]
    part = Selection(rows, [0])
    # New words after the original ending, with two words assigned the same instant.
    bounds = [2., 2.06, 2.06, 2.18, 2.2, 2.2, 2.2, 2.22]
    words = [(0., 2., ending)] + list(zip(bounds, bounds[1:], extra))
    preview = part.preview(words)
    assert preview[0].uncertain
    assert part.replace(rows, preview) == [dict(rows[0], marked=True)]
    # A real extension with distinct times, or a single instantaneous word, remains usable.
    words[6] = (2.2, 2.21, extra[5])
    words[7] = (2.21, 2.22, extra[6])
    assert part.preview(words)[0].text == ending + "".join(extra)


def test_existing_refrain_is_not_a_new_tail():
    rows = [dict(start=0, end=5, text="good day we say good day")]
    words = [(.1, 1., "Good day"), (1., 1., " we"), (1., 1., " sing"), (1., 2., " good day")]
    assert Selection(rows, [0]).preview(words)[0].text == "Good day we sing good day"


@pytest.mark.parametrize("ending,extra", [
    ("bright climate.", [" it.", " All", " right."]),
    ("الجو حار.", [" نعم", " هذا", " صحيح."]),
])
def test_weak_extension_with_one_untimed_word(ending, extra):
    rows = [dict(start=0, end=4, text=ending)]
    part = Selection(rows, [0])
    words = [(.2, 2., ending, .99), (2., 2.18, extra[0], .06),
             (2.18, 2.18, extra[1], .008), (2.18, 2.24, extra[2], .91)]
    assert part.preview(words)[0].uncertain
    words[2] = (2.18, 2.18, extra[1], .95)
    assert part.preview(words)[0].text == ending + "".join(extra)
    words[2] = (2.18, 2.24, extra[1], .008)
    words[3] = (2.24, 2.5, extra[2], .91)
    assert part.preview(words)[0].text == ending + "".join(extra)
