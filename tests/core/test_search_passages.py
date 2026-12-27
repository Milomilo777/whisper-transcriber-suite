"""Question fallback in transcript search, without an embedder."""
from contextlib import closing

import pytest

from core import search as sm


def add(db, name, lines):
    db.executemany(
        "INSERT INTO segments_fts VALUES (?,?,?,?,?,?)",
        [(name, i, line, sm.normalize_search_text(line), i * 2, i * 2 + 2)
         for i, line in enumerate(lines)],
    )


@pytest.mark.parametrize("first, second, query", [
    ("The bridge", "closed in March", "When was the bridge closed in March?"),
    ("می‌روند", "به دانشگاه", "کی میروند به دانشگاه؟"),
    ("هذا الكتاب", "عن الزراعة", "اين الكتاب عن الزراعة؟"),
    ("最早的铁路", "在上海开通", "最早的铁路在上海开通了吗？"),
    ("東京の電車", "駅に到着", "東京の電車はいつ駅に到着したの？"),
    ("สถานีรถไฟ", "กรุงเทพ", "สถานีรถไฟกรุงเทพอยู่ที่ไหน"),
    ("đường sắt", "Hà Nội", "đường sắt Hà Nội ở đâu?"),
    ("大桥", "关闭", "大桥关闭了吗"),
])
def test_adjacent(tmp_path, first, second, query):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "西/خانه‌ام.json", ["---", first, second])
        add(db, "b.json", [first])
        assert not sm.search(query, conn=db)
        best = sm.search(query, passages=True, conn=db)[0]
        assert best.passage and best.segment_index == 1 and best.start_seconds == 2
        assert best.text == first + " " + second
        assert best.passage_lines == (first, second)
        assert best.end_seconds == 6


def test_exact_unchanged_and_no_cross_file(tmp_path):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "a", ["bridge"])
        add(db, "b", ["closed"])
        hits = sm.search("bridge closed", conn=db, passages=True)
        assert all(" " not in h.text for h in hits)
        add(db, "c", ["the bridge was closed"])
        assert sm.search("bridge closed", conn=db, passages=True) == sm.search("bridge closed", conn=db)
        assert not sm.search("zebra", conn=db, passages=True)
        assert not sm.search("?!", conn=db, passages=True)


def test_rarity_limit_and_overlap(tmp_path):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "talk", [f"where was the {i}" for i in range(2500)] +
            ["orchard", "flooded"] + ["where was the"] * 20)
        add(db, "other", ["the orchard"])
        hits = sm.search("where was the orchard flooded?", conn=db, passages=True)
        assert "orchard flooded" in hits[0].text
        assert sum(h.json_path == "talk" for h in hits) <= 3
        assert sum("flooded" in h.text for h in hits) == 1
        assert len(sm.search("where was the orchard flooded?", conn=db, limit=1, passages=True)) == 1


def test_old_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(sm, "_trigram_supported", lambda: False)
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "a", ["火车", "到站"])
        assert sm.search("火车到站了吗", conn=db, passages=True)[0].text == "火车 到站"


def test_rare_terms_beat_background(tmp_path):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "a", ["where was the"] * 1000)
        add(db, "b", ["orchard flooded"])
        assert sm.search("where was the orchard flooded?", conn=db, passages=True)[0].json_path == "b"


def test_context_after_repeated_captions(tmp_path):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "a", ["这是什么地方？"] * 6 + ["这是花园。", "另一件事"])
        add(db, "b", ["unrelated"])
        hits = sm.search("请问这是什么地方？", conn=db, passages=True)
        assert len(hits) == 1
        assert hits[0].text == "这是什么地方？ 这是花园。"
        assert hits[0].end_seconds == 14


def test_short_questions_do_not_cross_long_silences(tmp_path):
    with closing(sm._open_db(tmp_path / "search.db")) as db:
        add(db, "a", ["moon", "crater"])
        db.execute("UPDATE segments_fts SET start_seconds=500,end_seconds=505 WHERE segment_index=1")
        hits = sm.search("which moon crater?", conn=db, passages=True)
        assert {h.text for h in hits} == {"moon", "crater"}
