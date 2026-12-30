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
    scan = lib.refresh(scope, Event())
    return lib.confirm(scope, scan.pending, Event())


@pytest.mark.parametrize("text,query", [
    ("می‌روم", "میروم"), ("كِتاب ١٢", "کتاب 12"), ("你好世界", "好世"),
    ("ทดสอบ", "ทดสอบ"), ("Tiếng Việt", "tieng viet"),
])
def test_confirm_seek_incremental_and_forget(scope, text, query, monkeypatch):
    media, side = make(scope.root, text)
    scan = lib.refresh(scope, Event())
    assert not lib.search(scope, query)
    assert lib.confirm(scope, scan.pending, Event()) == 1
    hit, = lib.search(scope, query)
    assert (hit.text, hit.start_seconds, hit.segment_index, hit.pair.media) == (text, 4.25, 0, media)
    assert lib.verify(scope, hit)
    monkeypatch.setattr(lib, "_digest", lambda *_: pytest.fail("unchanged file reread"))
    assert not lib.refresh(scope, Event()).pending
    lib.forget(scope)
    assert not lib.current() and not lib.verify(scope, hit)
    assert media.read_bytes() == b"first" and text in side.read_text(encoding="utf-8")
    with closing(sqlite3.connect(lib.db_path())) as db:
        assert not db.execute("select * from cues").fetchall()


@pytest.mark.parametrize("change", ["rename", "delete", "replace", "edit", "rights", "link"])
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
    elif change == "link":
        alias = media.with_name("other")
        os.link(media, alias)
    else:
        target = media if change == "replace" else side
        stamp = target.stat()
        target.write_bytes(b"other" if target == media else target.read_bytes().replace(b"4.25", b"5.25"))
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert not lib.verify(scope, hit)
    assert [h.pair.media for h in lib.search(scope, "میروم")] == [other]
    lib.refresh(scope, Event())
    with closing(sqlite3.connect(lib.db_path())) as db:
        assert db.execute("select count(*) from cues").fetchone()[0] == 1


def test_pending_and_old_workers_cannot_rebind(scope):
    media, _ = make(scope.root)
    scan = lib.refresh(scope, Event())
    media.write_bytes(b"second")
    assert lib.confirm(scope, scan.pending, Event()) == 0
    scan = lib.refresh(scope, Event())
    lib.forget(scope)
    newer = lib.add(scope.root)
    assert lib.confirm(scope, scan.pending, Event()) == 0
    assert not lib.search(newer, "میروم")


def test_ambiguous_invalid_and_missing(scope):
    media, _ = make(scope.root)
    media.with_suffix(".mp3").write_bytes(b"second")
    _, bad = make(scope.root / "bad")
    bad.write_text('[{"text":"unbound"}]')
    missing, gone = make(scope.root / "missing")
    gone.unlink()
    scan = lib.refresh(scope, Event())
    assert not scan.pending and [p.media for p in scan.missing] == [missing]
    assert scan.skipped


def test_cancel_and_restart(scope):
    for name in ("a", "b"):
        make(scope.root / name)
    scan = lib.refresh(scope, Event())
    cancel = Event()
    cancel.set()
    assert lib.confirm(scope, scan.pending, cancel) == 0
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


def test_verify_even_when_metadata_collides(scope, monkeypatch):
    media, side = make(scope.root)
    assert index(scope) == 1
    hit, = lib.search(scope, "میروم")
    monkeypatch.setattr(lib, "ready", lambda item: True)
    media.write_bytes(b"other")
    assert not lib.verify(scope, hit)
    media.write_bytes(b"first")
    side.write_bytes(side.read_bytes().replace(b"4.25", b"4.75"))
    assert not lib.verify(scope, hit)


def test_interrupted_first_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, "user_data_dir", lambda: tmp_path)
    lib.db_path().touch()
    assert lib.current() is None
    assert lib.add(tmp_path) == lib.current()


def test_large_cancel_restart_and_incremental(scope, monkeypatch):
    for i in range(10):
        make(scope.root / str(i), "你好" + "話" * 1000)
    pending = lib.refresh(scope, Event()).pending
    real_connect = lib._connect
    for count in (1, 5, 9):
        cancel = Event()

        def connect():
            db = real_connect()
            db.set_trace_callback(lambda sql: cancel.set() if sql == "COMMIT" else None)
            return db

        with monkeypatch.context() as m:
            m.setattr(lib, "_connect", connect)
            assert lib.confirm(scope, pending, cancel) == 1
        assert len(lib.search(lib.current(), "你好")) == count
        pending = lib.refresh(scope, Event()).pending
        if count != 9:
            assert lib.confirm(scope, pending[:3], Event()) == 3
            pending = pending[3:]
    assert index(scope) == 1
    changed = scope.root / "0" / "درس.mp4"
    changed.write_bytes(b"third")
    paths = []
    digest = lib._digest
    monkeypatch.setattr(lib, "_digest", lambda p, e: paths.append(p) or digest(p, e))
    assert len(lib.refresh(scope, Event()).pending) == 1
    assert paths == [changed]
    assert len(lib.search(scope, "你好")) == 9



def test_sqlite_full_rolls_back_one_whole_file(scope, monkeypatch):
    media, side = make(scope.root)
    side.write_text(json.dumps([dict(start=3600, end=3601, text="測試" * 10000)]), encoding="utf-8")
    pending = lib.refresh(scope, Event()).pending
    normal = lib._connect

    def full():
        conn = normal()
        size = conn.execute("PRAGMA page_count").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={size}")
        return conn

    with monkeypatch.context() as m:
        m.setattr(lib, "_connect", full)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            lib.confirm(scope, pending, Event())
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
        assert not lib.refresh(scope, Event()).pending
