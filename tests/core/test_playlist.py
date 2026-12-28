"""Flat yt-dlp results are only candidates for individual, ordinary downloads."""
from core.playlist import Entry, entries_from_probe


def clip(index, **overrides):
    return {"_type": "url", "id": str(index), "ie_key": "Youtube",
            "url": f"https://www.youtube.com/watch?v={index}",
            "title": "درس‌نامه", "duration": 10.5, **overrides}


def test_nested_channel_sections_stay_in_order_without_live_items():
    sections = [
        {"title": "Talks - Videos", "entries": [clip(i) for i in range(40)]},
        {"title": "Talks - Live", "entries": [
            None, clip(1), clip(102, is_live=True), clip(103, live_status="is_live"),
            clip(104, live_status="is_upcoming"), *[clip(i, live_status="was_live") for i in range(40, 47)],
        ]},
        {"title": "Talks - Shorts", "entries": [clip(i) for i in range(47, 63)]},
    ]
    entries = entries_from_probe({"entries": sections})
    assert [e.id for e in entries] == list(map(str, range(63)))
    assert [e.section for e in entries] == ["Videos"] * 40 + ["Live"] * 7 + ["Shorts"] * 16
    assert entries[0] == Entry("youtube", "0", clip(0)["url"], "درس‌نامه", 10.5, "Videos")


def test_course_limits_data_and_preserves_titles():
    course = [clip(i, title="中文" * 300) for i in range(502)]
    assert len(entries_from_probe({"entries": course[:32]})) == 32
    result = entries_from_probe({"entries": course})
    assert len(result) == 500 and result[-1].id == "499"
    assert result[-1].title == "中文" * 300
    assert entries_from_probe({"playlist_count": 32, "formats": [{}]}) == []


def test_long_channel_reserves_space_for_later_sections():
    entries = entries_from_probe({"entries": [
        {"title": "Videos", "entries": [clip(i) for i in range(500)]},
        {"title": "Live", "entries": [clip(500)]},
        {"title": "Shorts", "entries": [clip(501)]},
    ]})
    assert len(entries) == 500 and entries[497].id == "497"
    assert [entry.section for entry in entries[-2:]] == ["Live", "Shorts"]


def test_flat_and_full_entries_require_distinct_page_addresses():
    full = {"id": "42", "formats": [{}], "url": "https://cdn.invalid/media",
            "webpage_url": "https://vimeo.com/42", "extractor_key": "Vimeo"}
    result = entries_from_probe({"entries": [
        clip(42), clip(42, url="https://youtu.be/42"), full, clip(3, url="file:///movie"),
        clip(7, url="https://["), clip(8, url="http://"), clip(9, url="--version"),
        clip(10, availability="private"), clip(11, duration="n/a"), clip(12, duration=float("nan")),
    ]})
    assert [(e.site, e.id, e.duration) for e in result] == [
        ("youtube", "42", 10.5), ("vimeo", "42", None), ("youtube", "11", None), ("youtube", "12", None),
    ]
    assert result[1].url == full["webpage_url"]
    assert entries_from_probe({"entries": [full, dict(full, id="43")]}) == []
