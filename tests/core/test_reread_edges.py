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
