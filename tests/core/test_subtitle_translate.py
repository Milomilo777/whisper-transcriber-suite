import hashlib
import json
import os
import sqlite3
from contextlib import closing

import pytest

from core import convert
from core.subtitle_translate import Draft


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "راهنما film.srt"
    path.write_bytes(("1\r\n00:00:01,001 --> 00:00:02,001\r\n<i>Hello</i>\r\nthere!\r\n\r\n"
                      "2\r\n00:00:01,002 --> 00:00:03,456\r\nGoodbye\r\n").encode())
    return path


def test_reopen_and_preserve_versions(source, tmp_path):
    def open_it(code="fa"):
        return Draft.open(source, code, folder=tmp_path)
    draft = open_it()
    assert draft.lines[0].original == "Hello\nthere!"
    draft.keep(0, "می‌روم", 1)
    assert draft.position == 1
    assert open_it().lines[0].translation == "می‌روم"
    assert open_it().position == 1
    assert open_it("ar").empty == 2
    original = source.read_bytes()
    for changed, remaining in ((original.replace(b"001", b"000"), 1),
                               (original.replace(b"Hello", b"World"), 2)):
        source.write_bytes(changed)
        updated = open_it()
        assert updated.database != draft.database
        assert updated.empty == remaining
        assert updated.position == 0
    source.write_bytes(original)
    assert open_it().empty == 1


def test_move_and_edit_same_file(source, tmp_path):
    d = Draft.open(source, "fa", folder=tmp_path)
    d.keep(0, "می‌روم", 1)
    d.keep(1, "خداحافظ", 1)
    moved = source.rename(tmp_path / "ไทย 影片.srt")
    reopened = Draft.open(moved, "fa", folder=tmp_path)
    assert reopened.database == d.database and reopened.position == 1
    assert reopened.carried is None
    assert reopened.save().name == "ไทย 影片.fa.srt"
    moved.write_bytes(moved.read_bytes().replace(b"Hello", b"Hallo"))
    edited = Draft.open(moved, "fa", folder=tmp_path)
    assert edited.carried == 1 and edited.empty == 1
    assert [line.translation for line in edited.lines] == ["", "خداحافظ"]
    edited.keep(1, "", 0)
    again = Draft.open(moved, "fa", folder=tmp_path)
    assert again.carried is None and again.empty == 2
    assert Draft.open(moved, "ar", folder=tmp_path).carried is None


def test_shift_and_reorder_across_files(source, tmp_path):
    def snapshot(name, words, shift):
        return Draft.open(tmp_path / name, "vi", folder=tmp_path, segments=[
            dict(start=i + shift, end=i + shift + 1, text=w) for i, w in enumerate(words)])

    old = snapshot("old.json", ["می‌روم", "مرحبا", "سلام", "ไทย"], 0)
    for i, text in enumerate(("Tôi đi", "Chào", "Xin chào", "Thái")):
        old.keep(i, text, i)
    other = snapshot("other.json", ["می‌روم", "你好", "ภาษา", "Hello"], 1)
    assert other.empty == 4 and other.carried is None
    new = snapshot("new.json", ["ไทย", "میروم", "سلام", "مرحبا"], 10)
    assert new.carried == 3
    assert [line.translation for line in new.lines] == ["Thái", "", "Xin chào", "Chào"]
    assert snapshot("old.json", ["می‌روم", "مرحبا", "سلام", "ไทย"], 0).empty == 0


def test_ambiguous_repeats_and_speaker_change(source, tmp_path):
    def snapshot(words):
        return Draft.open(source, "en", folder=tmp_path, segments=[
            dict(start=i, end=i + 1, text=w, speaker=s) for i, (w, s) in enumerate(words)])

    old = snapshot([("好", "A"), ("好", "A"), ("نعم", "B"), ("行", "A"), ("سلام", "A")])
    for i, text in enumerate(("Good", "Okay", "Yes", "Fine", "Hello")):
        old.keep(i, text, i)
    new = snapshot([("好", "A"), ("نعم", "A"), ("行", "A"), ("行", "A"), ("سلام", "A")])
    assert new.carried == 1
    assert [line.translation for line in new.lines] == ["", "", "", "", "Hello"]


def test_first_open_of_path_bound_draft(source, tmp_path):
    cues = [(1.001, 2.001, "Hello\nthere!", ""), (1.002, 3.456, "Goodbye", "")]
    identity = [os.path.normcase(str(source.absolute())), "fa", cues]
    old = tmp_path / (hashlib.sha256(json.dumps(identity).encode()).hexdigest() + ".sqlite3")
    with closing(sqlite3.connect(old)) as db, db:
        db.execute("CREATE TABLE state (position INTEGER, revision INTEGER)")
        db.execute("INSERT INTO state VALUES (1, 5)")
        db.execute("CREATE TABLE cues (id INTEGER PRIMARY KEY, original TEXT, "
                   "start REAL, end REAL, translation TEXT)")
        db.executemany("INSERT INTO cues VALUES (?, ?, ?, ?, ?)",
                       [(i, text, a, b, "می‌روم" if not i else "") for i, (a, b, text, _) in enumerate(cues)])
    before = old.read_bytes()
    assert Draft.open(source, "ar", folder=tmp_path).empty == 2
    first = Draft.open(source, "fa", folder=tmp_path)
    assert first.position == 1 and first.lines[0].translation == "می‌روم"
    first.keep(1, "خداحافظ", 0)
    moved = source.rename(tmp_path / "دیگر.srt")
    assert Draft.open(moved, "fa", folder=tmp_path).empty == 0
    assert old.read_bytes() == before


def test_stale_writer_cannot_discard_edits(source, tmp_path):
    first, second = [Draft.open(source, "fa", folder=tmp_path) for _ in range(2)]
    first.keep(0, "درود", 1)
    with pytest.raises(ValueError):
        second.keep(0, "سلام", 1)
    assert second.lines[0].translation == ""
    assert Draft.open(source, "fa", folder=tmp_path).lines[0].translation == "درود"


def test_preserve_overlaps_empty_consent_and_collisions(source, tmp_path):
    raw = source.read_bytes()
    d = Draft.open(source, "es", folder=tmp_path)
    d.keep(0, "¡Hola!\n¿Qué tal?", 1)
    with pytest.raises(ValueError):
        d.save()
    dest = source.with_suffix(".es.srt")
    assert not dest.exists()
    dest.write_bytes(b"mine")
    out = d.save(use_original=True)
    assert out.name == dest.stem + " (1).srt"
    assert dest.read_bytes() == b"mine" and source.read_bytes() == raw
    data = convert.parse_to_segments(str(out), keep_lines=True)
    assert [(x["start"], x["end"], x["text"]) for x in data] == [
        (1.001, 2.001, "¡Hola!\n¿Qué tal?"), (1.002, 3.456, "Goodbye")]
    assert d.empty == 1


def test_vtt_and_search(tmp_path):
    source = tmp_path / "movie.VTT"
    source.write_text("WEBVTT\n\n00:01.100 --> 00:02.200\nمرحبا\n\n00:03.000 --> 00:04.000\n你好\n", encoding="utf8")
    d = Draft.open(source, "vi", folder=tmp_path)
    d.keep(0, "Chào <bạn> & tôi", 1)
    assert d.find("CHÀO") == 0 and d.find("你好") == 1
    assert d.find("absent") is None and d.find("") == 1
    d.keep(1, "Xin chào", 0)
    assert d.find("") is None
    out = d.save()
    assert out.name == "movie.vi.vtt"
    assert "Chào &lt;bạn&gt; &amp; tôi" in out.read_text("utf8")
    assert len(convert.parse_to_segments(str(out))) == 2


def test_target_limits_and_transcript(source, tmp_path):
    path = source.with_suffix(".json")
    path.write_text(json.dumps({"segments": [{"start": 0, "end": 1, "text": "Hello"}]}))
    for lang, marked in [("zh", True), ("en", False)]:
        d = Draft.open(path, lang, folder=tmp_path)
        d.keep(0, "你好世界你好世界你好", 0)
        assert d.warning(0) is marked
        assert d.save().suffix == ".srt"


@pytest.mark.parametrize("lang", ["../fa", "fa:stream", "", "fa/hi", "فارسی"])
def test_unsafe_target(source, tmp_path, lang):
    with pytest.raises(ValueError):
        Draft.open(source, lang, folder=tmp_path)


def test_refuse_ass_and_broken_source(source, tmp_path):
    source.with_suffix(".ass").write_bytes(source.read_bytes())
    with pytest.raises(ValueError):
        Draft.open(source.with_suffix(".ass"), "fr", folder=tmp_path)
    source.write_text("broken")
    with pytest.raises(ValueError):
        Draft.open(source, "fr", folder=tmp_path)


def test_partial_input_and_note_dialogue(source, tmp_path):
    source.write_bytes(source.read_bytes().replace(b"00:00:03,456", b"invalid"))
    with pytest.raises(ValueError):
        Draft.open(source, "th", folder=tmp_path)
    vtt = tmp_path / "notes.vtt"
    vtt.write_text("WEBVTT\n\nNOTE comment --> ignored\n\n00:01.000 --> 00:02.000\n"
                   "NOTE this word\n00:02.000 --> 00:03.000\nอีกครั้ง\n", encoding="utf8")
    assert Draft.open(vtt, "th", folder=tmp_path).empty == 2


def test_changed_viewer_snapshot_and_multiline_guard(source, tmp_path):
    rows = [dict(start=0, end=1, text="درود", speaker="A")]
    draft = Draft.open(source, "en", folder=tmp_path, segments=rows)
    draft.keep(0, "Hello\n\n00:00:01,120 --> 00:00:02,120\nagain", 0)
    assert len(convert.parse_to_segments(str(draft.save()))) == 1
    rows[0]["text"] = "سلام"
    assert Draft.open(source, "en", folder=tmp_path, segments=rows).empty == 1


def test_old_draft_recoverable_if_damaged(source, tmp_path):
    d = Draft.open(source, "es", folder=tmp_path)
    d.database.write_bytes(b"not a database")
    recovered = Draft.open(source, "es", folder=tmp_path)
    assert recovered.empty == 2 and recovered.damaged is not None
    assert recovered.damaged.read_bytes() == b"not a database"


def test_invisible_text(source, tmp_path):
    d = Draft.open(source, "fa", folder=tmp_path)
    d.keep(0, "\u200c\u200f", 1)
    assert d.empty == 2
    d.keep(0, "می‌خوانم", 1)
    assert d.empty == 1


def test_stale_export_and_changed_file(source, tmp_path):
    first, other = [Draft.open(source, "fa", folder=tmp_path) for _ in range(2)]
    first.keep(0, "نمی‌روم", 1)
    with pytest.raises(ValueError):
        other.save(use_original=True)
    assert not source.with_suffix(".fa.srt").exists()
    source.write_bytes(source.read_bytes().replace(b"Hello", b"Other"))
    with pytest.raises(ValueError):
        first.save(use_original=True)
    assert not source.with_suffix(".fa.srt").exists()
    out = first.save(use_original=True, destination=tmp_path / "old.srt", snapshot=True)
    assert "نمی‌روم" in out.read_text("utf8")


def test_mismatched_database(source, tmp_path):
    from core.subtitle_translate import IncompleteDraft
    d = Draft.open(source, "th", folder=tmp_path)
    d.keep(0, "ไทย", 0)
    source.write_bytes(source.read_bytes().replace(b"001", b"000"))
    other = Draft.open(source, "th", folder=tmp_path)
    raw = d.database.read_bytes()
    other.database.write_bytes(raw)
    with pytest.raises(IncompleteDraft):
        Draft.open(source, "th", folder=tmp_path)
    assert other.database.read_bytes() == raw


@pytest.mark.parametrize("bad", [None, {}, {"text": " "}, {"text": 5}, {"start": True},
                                 {"end": 0}, {"start": -1}, {"end": float("inf")}, {"end": None}])
def test_json_bad_row(source, tmp_path, bad):
    path = source.with_suffix(".json")
    good = dict(text="越南", start=1, end=2)
    path.write_text(json.dumps([good, bad if not bad else good | bad, good]))
    with pytest.raises(ValueError, match="2"):
        Draft.open(path, "vi", folder=tmp_path)


def test_dialogue_arrow_and_long_export(source, tmp_path):
    source.write_bytes(source.read_bytes().replace(b"Hello", b"A --> B"))
    d = Draft.open(source, "zh-hans", folder=tmp_path)
    d.keep(0, "你好", 1)
    assert Draft.open(source, "zh-Hans", folder=tmp_path).empty == 1
    assert d.save(use_original=True).name.endswith(".zh-Hans.srt")
    d.source = tmp_path / ("x" * 249 + ".srt")
    assert len(d.suggested_name) <= 240
    assert d.suggested_name.endswith(".zh-Hans.srt")
    d.source = tmp_path / ("é" * 83 + ".srt")
    assert d.suggested_name == "é" * 76 + ".zh-Hans.srt"


def test_swapped_database_during_keep(source, tmp_path):
    from core.subtitle_translate import IncompleteDraft
    d = Draft.open(source, "ar", folder=tmp_path)
    source.write_bytes(source.read_bytes().replace(b"Hello", b"Other"))
    alternate = Draft.open(source, "ar", folder=tmp_path)
    raw = alternate.database.read_bytes()
    d.database.write_bytes(raw)
    with pytest.raises(IncompleteDraft):
        d.keep(0, "أهلا", 1)
    assert d.database.read_bytes() == raw


def test_restore_timing_keeps_latest_edits_per_line(source, tmp_path):
    raw = source.read_bytes()
    def timing(n):
        source.write_bytes(raw.replace(b"00:00:", f"00:0{n}:".encode()))
        return Draft.open(source, "fa", folder=tmp_path)

    old = timing(1)
    old.keep(0, "می‌روم", 1)
    old.keep(1, "你好", 0)
    shifted = timing(2)
    shifted.keep(0, "می‌مانم", 1)
    old.keep(0, "می‌روم", 1)
    old.keep(1, "再见", 0)
    for n in (1, 2, 3):
        current = timing(n)
        assert [s.translation for s in current.lines] == ["می‌مانم", "再见"]
        assert "می‌مانم" in current.save().read_text("utf8")
    from core.subtitle_translate import StaleDraft
    with pytest.raises(StaleDraft):
        old.keep(1, "旧", 0)
    current.keep(0, "", 1)
    assert timing(1).lines[0].translation == ""


def test_timing_sync_requires_same_dialogue_and_path(source, tmp_path):
    def draft(path, shift, label):
        return Draft.open(path, "ar", folder=tmp_path, segments=[
            dict(text="نعم", speaker=label, start=shift, end=shift+1)])

    draft(source, 0, "A").keep(0, "أجل", 0)
    draft(source, 1, "B").keep(0, "لا", 0)
    draft(tmp_path / "other.json", 2, "A").keep(0, "غير", 0)
    assert draft(source, 0, "A").lines[0].translation == "أجل"


def test_recut_keeps_unique_edits_and_clears(source, tmp_path):
    def draft(words, shift, target="fa"):
        return Draft.open(source, target, folder=tmp_path, segments=[
            dict(start=i + shift, end=i + shift + 1, text=w) for i, w in enumerate(words)])

    words = ["Go", "Stop", "Ready", "好", "好", "نعم"]
    old = draft(words, 0)
    for i in range(len(words)):
        old.keep(i, str(i), i)
    cut = draft(["Stop", "Go", "ไทย", "好", "نعم", "نعم"], 1)
    assert [x.translation for x in cut.lines] == ["1", "0", "", "", "", ""]
    for i, value in enumerate(["", "می‌روم", "ใหม่", "你好", "أجل", "لا"]):
        cut.keep(i, value, i)
    draft(words, 3, "vi").keep(0, "Đi", 0)
    for shift in (2, 0):
        result = draft(words, shift)
        assert [x.translation for x in result.lines] == ["می‌روم", "", "2", "3", "4", "5"]
        assert result.carried == (5 if shift else None)
        assert result.empty == 1


@pytest.mark.parametrize("existing", [True, False])
def test_truncated_repeat_is_not_unique(source, tmp_path, existing):
    def draft(words):
        return Draft.open(source, "ar", folder=tmp_path, segments=[
            dict(start=i, end=i + 1, text=w) for i, w in enumerate(words)])

    words = ["نعم", "لا"]
    if existing:
        draft(words).keep(0, "أجل", 0)
    bad = draft(["نعم", "ربما", "نعم"])
    bad.keep(0, "خطأ", 0)
    with closing(sqlite3.connect(bad.database)) as db, db:
        db.execute("DELETE FROM cues WHERE id=2")
    assert draft(words).lines[0].translation == ("أجل" if existing else "")


@pytest.mark.parametrize("damage", ["blob", "gap"])
def test_skip_invalid_sibling(source, tmp_path, damage):
    bad = Draft.open(source, "fa", folder=tmp_path)
    bad.keep(1, "می‌روم", 1)
    with closing(sqlite3.connect(bad.database)) as db, db:
        if damage == "blob":
            db.execute("UPDATE cues SET original=x'80' WHERE id=0")
        else:
            db.execute("UPDATE cues SET id=3 WHERE id=1")
            db.execute("UPDATE edits SET id=3 WHERE id=1")
    source.write_bytes(source.read_bytes().replace(b"Hello", b"Hallo"))
    assert Draft.open(source, "fa", folder=tmp_path).empty == 2


@pytest.mark.parametrize("ext", ["srt", "vtt"])
def test_export_keeps_source_cue_numbers_after_resume(tmp_path, ext):
    source = tmp_path / f"می‌روم.{ext}"
    header = "WEBVTT\n\n" if ext == "vtt" else ""
    raw = ("042\n00:00:04,231 --> 00:00:05,001\nGo\n\n"
           "59\n00:00:06,000 --> 00:00:07,010\nStay\n\n")
    if ext == "vtt":
        raw = raw.replace(",", ".")
    source.write_text(header + raw, encoding="utf8")
    Draft.open(source, "fa", folder=tmp_path).keep(0, "می‌روم", 1)
    draft = Draft.open(source, "fa", folder=tmp_path)
    result = draft.save(use_original=True).read_text("utf8")
    assert result == header + raw.replace("Go", "می‌روم")


@pytest.mark.parametrize("joiner", ["\n\n", "\n"])
def test_number_follows_time_when_cues_are_sorted(tmp_path, joiner):
    path = tmp_path / "中文.srt"
    later = "52\n00:00:04,000 --> 00:00:05,000\n好"
    earlier = "16\n00:00:01,000 --> 00:00:02,000\nمی‌روم"
    path.write_text(later + joiner + earlier, encoding="utf8")
    draft = Draft.open(path, "vi", folder=tmp_path)
    assert draft.save(use_original=True).read_text("utf8") == earlier + "\n\n" + later + "\n\n"


@pytest.mark.parametrize("prefix", ["", "2\n", "0000000000000000002\n"])
def test_numeric_dialogue_is_not_a_cue_number(tmp_path, prefix):
    path = tmp_path / "ไทย.srt"
    path.write_text(prefix + "00:00:01,000 --> 00:00:02,000\n2026\n"
                    "00:00:02,000 --> 00:00:03,000\nไทย", encoding="utf8")
    result = Draft.open(path, "vi", folder=tmp_path).save(use_original=True).read_text("utf8")
    assert "2026\n\n" + ("3" if prefix else "2") + "\n00:00:02" in result


def test_year_retained_in_dialogue_is_not_also_a_number(tmp_path):
    path = tmp_path / "تاریخ.srt"
    path.write_text("00:00:01,000 --> 00:00:02,000\nسال\n\n2026\n"
                    "00:00:02,000 --> 00:00:03,000\nامروز", encoding="utf8")
    result = Draft.open(path, "vi", folder=tmp_path).save(use_original=True).read_text("utf8")
    assert result.count("2026") == 1 and "\n2\n00:00:02" in result
