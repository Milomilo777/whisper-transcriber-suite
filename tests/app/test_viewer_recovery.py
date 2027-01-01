import hashlib
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dialogs import viewer_recovery as vr
from app.dialogs.viewer_exports import file_stamp
from core.config import user_data_dir


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(vr, "pid_alive", lambda pid: False)
    path = tmp_path / "گفت‌وگو.json"
    path.write_text(json.dumps([{"text": "第一"}, {"text": "viết"}]), encoding="utf-8")
    return path


def written(path):
    item = vr.Recovery(str(path), file_stamp(str(path)))
    item.submit([{"text": "می‌روم"}], (0, "مي‌رویم"))
    assert item.idle.wait(5) and item.path.exists()
    return item


def age(path):
    old = time.time() - 30 * 86400
    os.utime(path, (old, old))


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError, None])
def test_recovery_prefers_newest_available_draft(source, monkeypatch, error):
    older = written(source)
    age(older.path)
    newer = vr.Recovery(str(source), file_stamp(str(source)))
    newer.submit([{"text": "مرحبا"}], (0, "สวัสดี"))
    assert newer.idle.wait(5) and newer.path.exists()
    again = vr.Recovery(str(source), file_stamp(str(source)))
    before = {p: p.read_bytes() for p in (older.path, newer.path)}
    stat = Path.stat

    def racing_stat(path, *args, **kwargs):
        if path == newer.path and error:
            raise error(path)
        return stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", racing_stat)
        expected = ([{"text": "می‌روم"}], (0, "مي‌رویم")) if error else ([{"text": "مرحبا"}], (0, "สวัสดี"))
        assert again.read() == expected
    chosen = older.path if error else newer.path
    assert again.previous == (chosen, hashlib.sha256(before[chosen]).digest())
    assert {p: p.read_bytes() for p in before} == before


def test_decline_hides_only_this_revision_and_restarts_retention(source):
    first = written(source)
    assert first.folder == user_data_dir() / "viewer-drafts"
    age(first.path)
    again = vr.Recovery(str(source), file_stamp(str(source)))
    assert again.read()
    again.decline()
    assert again.idle.wait(5)
    assert again.read() is None
    again.prune()
    kept, = first.folder.glob("*.declined")
    assert kept.read_bytes()
    fresh = written(source)
    assert again.read()
    age(kept)
    again.prune()
    assert not kept.exists() and fresh.path.exists()


def test_decline_never_hides_a_replacement(source):
    first = written(source)
    again = vr.Recovery(str(source), file_stamp(str(source)))
    assert again.read()
    first.submit([{"text": "new"}], None)
    assert first.idle.wait(5)
    again.decline()
    assert again.idle.wait(5)
    assert again.read() == ([{"text": "new"}], None)


def test_decline_through_viewer_does_not_prompt_again(source, monkeypatch):
    written(source)
    callbacks = []
    viewer = SimpleNamespace(
        json_path=str(source), _disk_stamp=file_stamp(str(source)), segments=json.loads(source.read_bytes()),
        _ear=None, _cue_drafts=set(), _dirty=False, _closing=False,
        after=lambda delay, cb: callbacks.append(cb) or len(callbacks),
    )
    asked = []
    monkeypatch.setattr(vr.messagebox, "askyesno", lambda *a, **k: asked.append(a) or False)
    for _ in range(2):
        watch = vr.Watch(viewer)
        assert watch.ready.wait(5)
        viewer._choosing_cue_edit = True
        watch.tick()
        viewer._choosing_cue_edit = False
        watch.tick()
        deadline = time.monotonic() + 5
        while watch.checking:
            assert time.monotonic() < deadline
            time.sleep(.005)
            callbacks.pop()()
        assert watch.store.idle.wait(5)
    assert len(asked) == 1
    assert asked[0][1] == "Recover the unsaved corrections?"
    assert viewer.segments == json.loads(source.read_bytes())


@pytest.mark.parametrize("change", ["missing", "replaced", "source", "split", "unchanged"])
def test_recovery_verifies_chosen_draft_across_confirmation(source, monkeypatch, change):
    first = written(source)
    callbacks, asked, applied, typing = [], [], [], []
    original = json.loads(source.read_bytes())
    viewer = SimpleNamespace(
        json_path=str(source), _disk_stamp=file_stamp(str(source)), segments=original,
        _ear=None, _cue_drafts=set(), _dirty=False, _closing=False,
        after=lambda delay, cb: callbacks.append(cb) or len(callbacks),
        _correct_by_ear=lambda *args: typing.append(args),
    )

    def apply(lines, label):
        applied.append(lines)
        viewer.segments = lines
        viewer._dirty = True

    def ask(*args, **kwargs):
        asked.append(args)
        if change == "split":
            viewer._choosing_cue_edit = True
        if change == "source":
            source.write_bytes(b"[]")
        if change == "replaced":
            before = first.path.stat()
            record = json.loads(first.path.read_bytes())
            record["lines"][0]["text"] = "می‌رود"
            first.path.write_bytes(json.dumps(record).encode())
            assert first.path.stat().st_size == before.st_size
            os.utime(first.path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return True

    viewer._apply_edit = apply
    monkeypatch.setattr(vr.messagebox, "askyesno", ask)
    watch = vr.Watch(viewer)
    assert watch.ready.wait(5) and watch.found
    if change == "missing":
        first.path.unlink()
    watch.tick()
    deadline = time.monotonic() + 5
    while watch.checking:
        assert time.monotonic() < deadline
        time.sleep(.005)
        callbacks.pop()()
    assert watch.store.idle.wait(5)
    assert len(asked) == (0 if change == "missing" else 1)
    if change == "unchanged":
        assert applied == [[{"text": "می‌روم"}]] and typing == [(0, "مي‌رویم")]
        assert watch.store.path.exists()
    else:
        assert not applied and not typing and viewer.segments is original
        assert not watch.store.accepted and not watch.store.path.exists()
        if change == "split":
            assert watch.found
        if change == "replaced":
            assert json.loads(first.path.read_bytes())["lines"] == [{"text": "می‌رود"}]


@pytest.mark.parametrize("change", ["same", "gone", "changed", "live", "damaged"])
def test_prune_only_expired_orphans(source, change, monkeypatch):
    first = written(source)
    other = source.with_name("another.json")
    other.write_bytes(b"[]")
    again = vr.Recovery(str(other), file_stamp(str(other)))
    if change == "gone":
        source.unlink()
    elif change == "changed":
        source.write_bytes(b"[]")
    elif change == "live":
        source.unlink()
        monkeypatch.setattr(vr, "pid_alive", lambda pid: True)
    elif change == "damaged":
        first.path.write_bytes(b"{")
    again.prune()
    assert first.path.exists()
    age(first.path)
    again.prune()
    assert first.path.exists() == (change not in {"gone", "changed"})


def test_unchanged_words_stay_on_disk_in_the_original(source):
    original = [{"text": "ภาษาไทย", "words": [{"word": "こんにちは"}] * 1000}, {"text": "old"}]
    source.write_text(json.dumps(original), encoding="utf-8")
    first = vr.Recovery(str(source), file_stamp(str(source)), original)
    changed = [{"text": "new"}, original[0]]
    first.submit(changed, (0, "می‌رویم"))
    assert first.idle.wait(5)
    assert first.path.stat().st_size < 1000
    again = vr.Recovery(str(source), file_stamp(str(source)), json.loads(source.read_bytes()))
    assert again.read() == (changed, (0, "می‌رویم"))
    for bad in (-1, 2, True):
        record = json.loads(first.path.read_bytes())
        record["lines"] = [bad]
        first.path.write_text(json.dumps(record), encoding="utf-8")
        assert again.read() is None


def test_preview_saved_duplicates_and_previous_base(source, monkeypatch):
    source = source.with_name("語a" * 55 + ".json")
    cue = dict(start=1.2341, end=2, text="می‌روم\r\n第二")
    original = [cue, cue]
    source.write_bytes(json.dumps(original).encode())
    store = vr.Recovery(str(source), file_stamp(str(source)), original)
    store.submit([dict(cue, start=1.2344, text="می‌روم\n第二")], None)
    assert store.idle.wait(5)
    store.preserve()
    source.write_bytes(b"[]")
    callbacks, prompts = [], []
    viewer = SimpleNamespace(
        json_path=str(source), _disk_stamp=file_stamp(str(source)), segments=[],
        _ear=None, _cue_drafts=set(), _dirty=False, _closing=False,
        after=lambda delay, cb: callbacks.append(cb) or len(callbacks),
    )
    monkeypatch.setattr(vr.messagebox, "askyesno", lambda title, msg, **kw: prompts.append(msg))
    watch = vr.Watch(viewer)
    assert watch.ready.wait(5)
    watch.tick()
    deadline = time.monotonic() + 5
    while watch.checking:
        assert time.monotonic() < deadline
        time.sleep(.005)
        callbacks.pop()()
    assert watch.store.idle.wait(5)
    assert "Draft only: 0 · Original only: 1" in prompts[0]
    assert "Original: #2 00:00:01.234" in prompts[0]
    assert "Recovery copy:" in prompts[0] and source.read_bytes() == b"[]"


def test_preview_changes_and_typing():
    cue = dict(start=0, end=1, text="می‌روم")
    assert not vr._preview([cue], ([dict(cue, words=[])], None))
    assert vr._preview([cue], ([cue], (0, "秘密"))) == "\nAn unfinished line is saved."
    changed = [dict(cue, speaker="أ"), dict(cue, text="میروم"), dict(cue, end=1.001)]
    preview = vr._preview([cue] * 3, (changed, (0, "秘密")))
    assert "Draft only: 3 · Original only: 3" in preview
    assert preview.count("#1 ") == preview.count("#2 ") == 2 and "#3 " not in preview
    assert "unfinished" in preview and all(x not in preview for x in ("می", "秘密", "أ"))
    assert not vr._preview(None, (changed, None))
    for start, end in [(1, 1), (1e300, 2e300)]:
        assert not vr._preview([cue], ([dict(cue, start=start, end=end)], None))
    for bad in (None, -1, True, float("inf"), float("nan"), 2, "bad"):
        assert not vr._preview([cue], ([dict(cue, start=bad)], (0, "編")))


def test_siblings_after_save(source):
    original = json.loads(source.read_bytes())
    def reopen():
        return vr.Recovery(str(source), file_stamp(str(source)), json.loads(source.read_bytes()))

    for text in ("می‌روم", "می‌مانم", "ภาษาไทย"):
        item = reopen()
        item.submit([item.original[1], {"text": text}], (1, text + "!"))
        assert item.idle.wait(5)
    seen = set()
    for i in range(3):
        store = reopen()
        lines, typing = store.read()
        assert lines[0] == original[1]
        assert typing == (1, lines[1]["text"] + "!")
        seen.add(lines[1]["text"])
        if i:
            assert json.loads(store.base) == original
        else:
            store.preserve()
            source.write_bytes(b'[{"text":"different"}]')
        store.accepted = True
        store.submit(None, None)
        assert store.idle.wait(5)
    assert len(seen) == 3 and reopen().read() is None


def test_late_sibling_needs_verified_base(source):
    stamp = file_stamp(str(source))
    original = json.loads(source.read_bytes())
    store = vr.Recovery(str(source), stamp, original)
    sibling = vr.Recovery(str(source), stamp, original)
    store.accepted = True
    store.preserve()
    source.write_bytes(b"[]")
    sibling.submit(original, (0, "你好"))
    assert sibling.idle.wait(5)
    def reopen():
        return vr.Recovery(str(source), file_stamp(str(source)))
    assert reopen().read() == (original, (0, "你好"))
    age(sibling.path)
    reopen().prune()
    assert sibling.path.exists()
    base, = store.folder.glob("*.base")
    base.write_bytes(b"[{}, {}]")
    assert reopen().read() is None


def test_late_autosave(source):
    original = json.loads(source.read_bytes())
    a, b = [vr.Recovery(str(source), file_stamp(str(source)), original) for _ in range(2)]
    # The other viewer saves before the first draft exists.
    source.write_bytes(b"[]")
    b.submit([original[1], {"text": "می‌روم"}], (1, "می‌مانم"))
    assert b.idle.wait(5)
    reopened = vr.Recovery(str(source), file_stamp(str(source)))
    assert reopened.read() == ([original[1], {"text": "می‌روم"}], (1, "می‌مانم"))


@pytest.mark.parametrize("moved", [True, False])
def test_recreate_with_sibling(source, monkeypatch, moved):
    from app.dialogs import transcript_viewer as tv

    raw = source.read_bytes()
    stamp = file_stamp(str(source))
    original = json.loads(raw)
    store, sibling = [vr.Recovery(str(source), stamp, original) for _ in range(2)]
    sibling.submit(original, (0, "می‌روم"))
    assert sibling.idle.wait(5)
    if moved:
        source.rename(source.with_suffix(".moved"))
    viewer = SimpleNamespace(
        json_path=str(source), media_path=None, _disk_stamp=stamp, _dirty=True,
        segments=[{"start": 0, "end": 1, "text": "中文"}], _confirm_legacy_exports=False,
        _recovery=SimpleNamespace(store=store, close=lambda: None),
        _mark_unsaved=lambda: None, _queue_exports=lambda paths: None,
    )
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)
    monkeypatch.setattr(tv, "notify", lambda *a, **kw: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: pytest.fail("save failed"))
    monkeypatch.setattr(vr, "Watch", lambda v: None)
    monkeypatch.setattr(store, "preserve", lambda: pytest.fail("full recovery read on Save"))
    tv.TranscriptViewer._save_changes(viewer)
    assert not viewer._dirty and json.loads(source.read_bytes())[0]["text"] == "中文"
    assert vr.Recovery(str(source), file_stamp(str(source))).read() == (original, (0, "می‌روم"))


def test_expire_discarded_base(source):
    store = vr.Recovery(str(source), file_stamp(str(source)), json.loads(source.read_bytes()))
    store.submit(store.original, (0, "中文"))
    assert store.idle.wait(5)
    store.submit(None, None)
    assert store.idle.wait(5)
    base, = store.folder.glob("*.base")
    age(base)
    store.read()
    store.prune()
    assert not base.exists()


def test_first_draft_during_expiry(source, monkeypatch):
    store = vr.Recovery(str(source), file_stamp(str(source)), json.loads(source.read_bytes()))
    store.preserve()
    base, = store.folder.glob("*.base")
    age(base)
    read = Path.read_bytes

    def racing_read(path):
        data = read(path)
        if path == base:
            monkeypatch.setattr(Path, "read_bytes", read)
            store.submit(store.original, (0, "می‌روم"))
            assert store.idle.wait(5)
        return data

    monkeypatch.setattr(Path, "read_bytes", racing_read)
    store.read()
    assert store.path.exists() and base.exists()


@pytest.mark.parametrize("long", [False, True])
def test_base_name_is_short_and_the_old_long_one_is_found(source, long):
    original = json.loads(source.read_bytes())
    store = vr.Recovery(str(source), file_stamp(str(source)), original)
    store.submit(original, (0, "draft"))
    assert store.idle.wait(5)
    base, = store.folder.glob("*.base")
    # A Store profile can take 155 characters before this name.
    assert len(base.name) <= 90
    if long:
        base.rename(base.with_name(f"{vr._key(store.source, b'')}-{store.key}.base"))
        again = vr.Recovery(str(source), file_stamp(str(source)), original)
        again.preserve()
        assert len(list(store.folder.glob("*.base"))) == 1
    source.write_bytes(b"[]")
    assert vr.Recovery(str(source), file_stamp(str(source))).read() == (original, (0, "draft"))
