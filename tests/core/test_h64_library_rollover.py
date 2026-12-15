"""A cached filter result must give the same replacement as a cold search."""
from core import search


def test_replacing_a_word_after_character_cache_turnover_keeps_its_separator(monkeypatch):
    text = "Cafe\u0301 Stra\u00dfe"
    caches = (search._folded_non_ascii, search._match_text, search._match_index,
              search._index, search._split_edges)
    for cache in caches:
        cache.cache_clear()
    monkeypatch.setitem(search._CHAR_FOLDS, True, search._CharFolds(True))
    try:
        assert search.folded_contains(text, "cafe")
        other = "".join(chr(0x4E00 + i) for i in range(20002))
        assert search.folded_contains(other, other[0])
        assert "\u0301" not in search._CHAR_FOLDS[True]
        assert search.replace_folded(text, "strasse", "Road") == ("Cafe\u0301 Road", 1)
    finally:
        for cache in caches:
            cache.cache_clear()
