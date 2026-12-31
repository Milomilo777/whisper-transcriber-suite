"""Opt-in folder search never borrows history provenance."""
import json
import os
import sqlite3
from contextlib import closing
from threading import Event

import pytest

from core import library_index as lib


def make(folder, text="می‌روم"):
    folder.mkdir(parents=True, exist_ok=True)
    media = folder / "درس.mp4"
    media.write_bytes(b"first")
    side = media.with_suffix(".json")
    side.write_text(json.dumps([dict(start=4.25, end=6, text=text)], ensure_ascii=False), encoding="utf-8-sig")
    return media, side


@pytest.fixture
def scope(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, "user_data_dir", lambda: tmp_path)
    root = tmp_path / "video"
    root.mkdir()
    return lib.add(root)


def index(scope):
    return lib.refresh(scope, Event()).indexed

@pytest.mark.parametrize("text,query", [
    ("می‌روم", "میروم"), ("كِتاب ١٢", "کتاب 12"), ("你好世界", "好世"),
    ("ทดสอบ", "ทดสอบ"), ("Tiếng Việt", "tieng viet"),
])
def test_auto_seek_incremental_and_forget(scope, text, query, monkeypatch):
    media, side = make(scope.root, text)
    scan = lib.refresh(scope, Event())
    assert scan.indexed == 1
    hit, = lib.search(scope, query)
    assert (hit.text, hit.start_seconds, hit.segment_index, hit.pair.media) == (text, 4.25, 0, media)
    assert lib.verify(scope, hit)
    with monkeypatch.context() as m:
        m.setattr(type(side), "read_bytes", lambda *_: pytest.fail("unchanged file reread"))
        assert not index(scope)
    lib.forget(scope)
    assert not lib.current() and not lib.verify(scope, hit)
    assert media.read_bytes() == b"first" and text in side.read_text(encoding="utf-8")
    with closing(sqlite3.connect(lib.db_path())) as db:
        assert not db.execute("select * from cues").fetchall()


@pytest.mark.parametrize("change", ["rename", "delete", "replace", "edit", "rights", "mtime"])
def test_no_stale_result(scope, change, monkeypatch):
    media, side = make(scope.root / "one")
    other, _ = make(scope.root / "two")
    assert index(scope) == 2
    hits = lib.search(scope, "میروم")
    hit, = [h for h in hits if h.pair.media == media]
    if change == "rename":
        media.rename(media.with_name("new.mp4"))
    elif change == "delete":
        side.unlink()
    elif change == "rights":
        original = type(side).open

        def denied(path, *a, **kw):
            if path == side:
                raise PermissionError
            return original(path, *a, **kw)

        monkeypatch.setattr(type(side), "open", denied)
    elif change == "mtime":
        stamp = media.stat()
        os.utime(media, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2000000000))
    else:
        target = media if change == "replace" else side
        stamp = target.stat()
        target.write_bytes(b"longer" if target == media else b"[]")
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert not lib.verify(scope, hit)
    assert [h.pair.media for h in lib.search(scope, "میروم")] == [other]
    lib.refresh(scope, Event())
    with closing(sqlite3.connect(lib.db_path())) as db:
        assert db.execute("select count(*) from cues").fetchone()[0] == (2 if change in ("mtime", "replace") else 1)


def test_old_workers_cannot_rebind(scope):
    make(scope.root)
    lib.forget(scope)
    newer = lib.add(scope.root)
    assert index(scope) == 0
    assert not lib.search(newer, "میروم")


def test_ambiguous_invalid_and_missing(scope):
    media, _ = make(scope.root)
    media.with_suffix(".mp3").write_bytes(b"second")
    media.with_suffix(".srt").write_text("1\n00:00:04,000 --> 00:00:05,000\nother")
    _, bad = make(scope.root / "bad")
    bad.write_text('[{"text":"unbound"}]')
    missing, gone = make(scope.root / "missing")
    gone.unlink()
    scan = lib.refresh(scope, Event())
    assert scan.indexed == 1 and [p.media for p in scan.missing] == [missing]
    # The other formats of an indexed recording are no problem to report.
    assert scan.skipped == {bad: "untimed"}
    assert lib.search(scope, "میروم")[0].pair.media == media


def test_cancel_and_restart(scope):
    for name in ("a", "b"):
        make(scope.root / name)
    cancel = Event()
    cancel.set()
    assert lib.refresh(scope, cancel).indexed == 0
    assert not lib.search(scope, "میروم")
    assert index(lib.current()) == 2
    assert len(lib.search(scope, "میروم")) == 2


def test_private_tree_and_transient_denial(scope, monkeypatch):
    make(scope.root / ".hidden")
    private = scope.root / "private"
    make(private)
    marker = private / ".wts-skip"
    marker.touch()
    assert index(scope) == 0
    marker.unlink()
    assert index(scope) == 1
    with monkeypatch.context() as m:
        def deny(_):
            raise PermissionError
        m.setattr(type(private), "iterdir", deny)
        assert lib.refresh(scope, Event()).skipped
    assert len(lib.search(scope, "میروم")) == 1
    marker.touch()
    assert not lib.search(scope, "میروم")


def test_queue_rechecks_missing(scope):
    _, side = make(scope.root)
    raw = side.read_bytes()
    side.unlink()
    item, = lib.refresh(scope, Event()).missing
    assert lib.still_missing(item)
    side.write_bytes(raw)
    assert not lib.still_missing(item)
    side.unlink()
    item.media.write_bytes(b"other")
    assert not lib.still_missing(item)


def test_metadata_only_and_hardlinks(scope, monkeypatch):
    media, side = make(scope.root)
    for path in (media, side):
        os.link(path, path.with_suffix(path.suffix + ".alias"))
    original = type(side).open

    def guard(path, *args, **kw):
        assert path != media
        return original(path, *args, **kw)

    monkeypatch.setattr(type(side), "open", guard)
    assert index(scope) == 1
    hit, = lib.search(scope, "میروم")
    assert lib.verify(scope, hit)
    assert not index(scope)


def test_interrupted_first_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, "user_data_dir", lambda: tmp_path)
    lib.db_path().touch()
    assert lib.current() is None
    assert lib.add(tmp_path) == lib.current()


def test_large_cancel_restart_and_incremental(scope, monkeypatch):
    for i in range(10):
        make(scope.root / str(i), "你好" + "話" * 1000)
    real_connect = lib._connect
    for count in (1, 5, 9):
        commits = []
        cancel = Event()

        def connect():
            db = real_connect()
            def trace(sql):
                if sql == "COMMIT":
                    commits.append(sql)
                    if len(commits) == (1 if count == 1 else 4):
                        cancel.set()
            db.set_trace_callback(trace)
            return db

        with monkeypatch.context() as m:
            m.setattr(lib, "_connect", connect)
            lib.refresh(scope, cancel)
        assert len(lib.search(lib.current(), "你好")) == count
    assert index(scope) == 1
    changed = scope.root / "0" / "درس.mp4"
    changed.write_bytes(b"longer")
    paths = []
    read = type(changed).read_bytes
    monkeypatch.setattr(type(changed), "read_bytes", lambda p: paths.append(p) or read(p))
    assert len(lib.search(scope, "你好")) == 9
    assert index(scope) == 1
    assert paths == [changed.with_suffix(".json")]
    assert len(lib.search(scope, "你好")) == 10


def test_sqlite_full_rolls_back_one_whole_file(scope, monkeypatch):
    media, side = make(scope.root)
    side.write_text(json.dumps([dict(start=3600, end=3601, text="測試" * 10000)]), encoding="utf-8")
    normal = lib._connect

    def full():
        conn = normal()
        size = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={size}")
        return conn

    with monkeypatch.context() as m:
        m.setattr(lib, "_connect", full)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            index(scope)
    assert not lib.search(scope, "測試")
    assert index(scope) == 1
    hit, = lib.search(scope, "測試")
    assert hit.start_seconds == 3600 and hit.pair.media == media


def test_long_unicode_paths_and_ancestor_link(scope):
    folder = scope.root / ("درس" * 38) / ("語" * 60) / ("漢" * 60)
    media, side = make(folder)
    assert index(scope) == 1
    hit, = lib.search(scope, "میروم")
    assert hit.pair.media == media and lib.verify(scope, hit)
    if os.name != "nt":
        moved = folder.rename(scope.root.parent / "moved")
        folder.symlink_to(moved, target_is_directory=True)
        assert side.exists()
        assert not lib.verify(scope, hit)
        assert not lib.search(scope, "میروم")
        assert not index(scope)

@pytest.mark.parametrize("suffix", [".fa", ".zh-Hans", ".en-translated (2)", " (2)", " (2).ar",
                                    ".retry-abcdef123456", ".bilingual.فارسی", ".vi.sdh"])
def test_suffix_and_queue(scope, suffix):
    media, side = make(scope.root)
    side.unlink()
    item, = lib.refresh(scope, Event()).missing
    unrelated = media.with_name(media.stem + ".chapter.srt")
    unrelated.write_text("1\n00:00:04,000 --> 00:00:05,000\nwrong")
    assert lib.still_missing(item)
    sub = media.with_name(media.stem + suffix + ".SRT")
    sub.write_text("1\n00:00:04,000 --> 00:00:05,000\nسلام", encoding="utf-16")
    assert not lib.still_missing(item)
    assert index(scope) == 1
    hit, = lib.search(scope, "سلام")
    assert hit.pair.side == sub and hit.start_seconds == 4


def test_priority_fallback_literal_and_cache(scope, monkeypatch):
    media, side = make(scope.root)
    audio = media.with_suffix(".mp3")
    audio.write_bytes(b"x")
    vtt = media.with_suffix(".vi.vtt")
    vtt.write_text("WEBVTT\n\n00:04.000 --> 00:05.000 align:start\nTiếng Việt", encoding="utf8")
    media.with_suffix(".srt").write_text("1\n00:00:04,000 --> 00:00:05,000\nother")
    assert index(scope) == 1
    assert lib.search(scope, "میروم")[0].pair.media == media
    assert not lib.search(scope, "tieng viet")
    side.write_text("[]")
    assert index(scope) == 1
    assert lib.search(scope, "tieng viet")[0].pair.side == vtt
    with monkeypatch.context() as m:
        m.setattr(type(side), "read_bytes", lambda *_: pytest.fail("unchanged invalid reread"))
        assert not index(scope)
    literal = media.with_suffix(".vi.mp4")
    literal.write_bytes(b"literal")
    assert index(scope) == 2
    assert lib.search(scope, "tieng viet")[0].pair.media == literal
    assert lib.search(scope, "other")[0].pair.media == media
    assert not lib.search(scope, "میروم")


@pytest.mark.parametrize("attrs", [0x400, 0x1000, 0x40000, 0x400000])
def test_resident_cloud_and_recall(scope, monkeypatch, attrs):
    from types import SimpleNamespace
    media, side = make(scope.root)
    original = type(media).lstat

    def metadata(path):
        st = original(path)
        if path not in (scope.root, media, side):
            return st
        return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_mtime_ns=st.st_mtime_ns,
                               st_file_attributes=attrs if path == media else 0x400)

    monkeypatch.setattr(type(media), "lstat", metadata)
    result = lib.refresh(scope, Event())
    if attrs == 0x400:
        assert result.indexed == 1
    else:
        assert result.skipped[media] == "unreadable" and not result.indexed


@pytest.mark.parametrize("alias", [".mp4", ".mp3", ".wav"])
def test_hardlink_to_media_is_not_a_transcript(scope, monkeypatch, alias):
    media, side = make(scope.root)
    side.unlink()
    other = media.with_suffix(alias)
    if alias == ".wav":
        other = media.with_name("different.wav")
    other.write_bytes(b"not a subtitle")
    os.link(other, side)
    monkeypatch.setattr(type(side), "read_bytes", lambda p: pytest.fail("read recording alias"))
    result = lib.refresh(scope, Event())
    assert result.skipped[side] == "unreadable"


@pytest.mark.parametrize("promote_side", [False, True])
def test_promotion_cancel_and_empty_video(scope, monkeypatch, promote_side):
    video, _ = make(scope.root)
    if promote_side:
        video.with_suffix(".json").unlink()
        video.with_suffix(".srt").write_text("1\n00:00:04,000 --> 00:00:05,000\nمی‌روم", encoding="utf8")
    audio = video.with_suffix(".mp3")
    audio.write_bytes(b"audio")
    video.write_bytes(b"")
    assert index(scope) == 1
    assert lib.search(scope, "میروم")[0].pair.media == audio
    if promote_side:
        make(scope.root)
    video.write_bytes(b"video")
    cancel = Event()
    original = lib._connect

    def connect():
        db = original()
        db.set_trace_callback(lambda sql: cancel.set() if sql == "COMMIT" else None)
        return db

    monkeypatch.setattr(lib, "_connect", connect)
    lib.refresh(scope, cancel)
    hit, = lib.search(scope, "میروم")
    assert hit.pair.media == video


def test_literal_spelling(scope):
    # APFS may map both spellings to one inode. Exercise the exact pair
    # independently of the filesystem, then index two distinct files.
    first, second, side = (scope.root / name for name in ("Straße.mp4", "Strasse.mp4", "Straße.json"))
    assert list(lib._groups([first, second, side])) == [([first], [side]), ([second], [])]
    first.write_bytes(b"media")
    if second.exists() and second.samefile(first):
        second = second.with_suffix(".wav")
    second.write_bytes(b"media")
    assert not second.samefile(first)
    (scope.root / "Straße.json").write_text('[{"start":0,"end":1,"text":"straße"}]', encoding="utf8")
    result = lib.refresh(scope, Event())
    hit, = lib.search(scope, "straße")
    assert hit.pair.media.name == "Straße.mp4"
    assert [item.media for item in result.missing] == [second]


def test_queue_video_arrived(scope):
    audio = scope.root / "泰語.mp3"
    audio.write_bytes(b"audio")
    item, = lib.refresh(scope, Event()).missing
    assert lib.still_missing(item)
    audio.with_suffix(".mp4").write_bytes(b"movie")
    assert not lib.still_missing(item)


def test_queue_batch_cache(scope, monkeypatch):
    for name in ("你好", "محاضرة", "درخت", "สวัสดี", "Tiếng Việt"):
        (scope.root / (name + ".mp4")).write_bytes(b"media")
    items = lib.refresh(scope, Event()).missing
    calls = []
    listdir = type(scope.root).iterdir
    monkeypatch.setattr(type(scope.root), "iterdir", lambda p: calls.append(p) or listdir(p))
    cache = {}
    assert len(items) == 5 and all(lib.still_missing(i, cache) for i in items)
    assert calls == [scope.root]


def test_side_mtime_only_and_wrapped_json(scope):
    media, side = make(scope.root)
    side.write_text(json.dumps({"segments": [{"start": 4, "end": 6, "text": "مرحبا"}]}))
    assert index(scope) == 1
    hit, = lib.search(scope, "مرحبا")
    old = side.stat()
    side.write_text(json.dumps({"segments": [{"start": 4, "end": 6, "text": "سلامی"}]}))
    os.utime(side, ns=(old.st_atime_ns, old.st_mtime_ns + 2000000000))
    assert side.stat().st_size == old.st_size
    assert not lib.verify(scope, hit) and not lib.search(scope, "مرحبا")
    assert index(scope) == 1 and lib.search(scope, "سلامی")[0].pair.media == media

def test_windows_case_video(scope, monkeypatch):
    monkeypatch.setattr(os.path, "normcase", lambda s: str(s).lower())
    (scope.root / "TALK.mp4").write_bytes(b"video")
    (scope.root / "talk.mp3").write_bytes(b"audio")
    (scope.root / "talk.json").write_text('[{"text":"hello","start":1,"end":2}]')
    found = lib.refresh(scope, Event())
    assert not found.missing
    assert lib.search(scope, "hello")[0].pair.media.name == "TALK.mp4"


def test_share_checks_ancestors_once_per_walk(scope, monkeypatch):
    for name in ("家", "بيت", "خانه"):
        make(scope.root / name)
    calls = []
    original = type(scope.root).lstat

    def track(path):
        if path == scope.root.parent:
            calls.append(path)
        return original(path)

    monkeypatch.setattr(type(scope.root), "lstat", track)
    assert index(scope) == 3
    assert len(calls) == 1
    assert lib.search(scope, "میروم")
    assert len(calls) > 1


def test_damaged_json_and_untimed_are_distinct(scope):
    _, damaged = make(scope.root / "ภาษาไทย")
    damaged.write_bytes(b"{")
    _, untimed = make(scope.root / "中文")
    untimed.write_text('[{"text":"你好"}]', encoding="utf8")
    for _ in range(2):
        scan = lib.refresh(scope, Event())
        assert scan.skipped == {damaged: "unreadable", untimed: "untimed"}


@pytest.mark.parametrize("sidecar,atomic", [(True, True), (True, False), (False, True)])
def test_restored_time(scope, sidecar, atomic):
    media, side = make(scope.root, "你好")
    assert index(scope) == 1
    hit, = lib.search(scope, "你好")
    target = side if sidecar else media
    stamp = target.stat()
    data = side.read_bytes().replace("你好".encode(), "再見".encode()) if sidecar else b"other"
    new = target.with_suffix(".new") if atomic else target
    new.write_bytes(data)
    os.utime(new, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    if atomic:
        new.replace(target)
    assert not lib.verify(scope, hit)
    assert not (atomic and lib.unchanged(hit.pair))
    assert not lib.search(scope, "你好")
    assert index(scope) == 1 and not lib.verify(scope, hit)
    assert lib.search(scope, "再見" if sidecar else "你好")


def test_metadata_changes_keep_the_result(scope, monkeypatch):
    media, side = make(scope.root, "你好")
    assert index(scope) == 1
    hit, = lib.search(scope, "你好")
    before = [lib._revision(p, p.lstat()) for p in (media, side)]
    # A new link moves the change time and nothing a reader can see.
    for path in (media, side):
        os.link(path, scope.root.parent / ("link" + path.suffix))
    assert all(lib._revision(p, p.lstat()) != old for p, old in zip((media, side), before))
    assert lib.search(scope, "你好") == [hit] and lib.verify(scope, hit) and lib.unchanged(hit.pair)
    assert index(scope) == 0
    fresh, = lib.search(scope, "你好")
    assert fresh.pair_id == hit.pair_id and fresh.pair != hit.pair
    # A share that renumbers its files, or knows no change time, loses nothing.
    real = lib._revision
    for change in (lambda s: s.rpartition(":")[0] + ":77",
                   lambda s: ":".join([*s.split(":")[:2], "0", s.split(":")[3]])):
        monkeypatch.setattr(lib, "_revision", lambda *a, change=change: change(real(*a)))
        assert lib.search(scope, "你好") and index(scope) == 0
        monkeypatch.setattr(lib, "_revision", real)
        assert index(scope) == 0
