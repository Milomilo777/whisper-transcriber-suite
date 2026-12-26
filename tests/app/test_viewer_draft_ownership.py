"""A draft filename is not proof the viewer still owns the file."""
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from app.dialogs import viewer_recovery as vr


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(vr, "pid_alive", lambda pid: False)
    source = tmp_path / "گفت‌وگو.json"
    source.write_bytes(b"[]")
    return vr.Recovery(str(source), vr.file_stamp(str(source)))


def submit(store, text):
    store.submit([{"text": text}] if text else None, None)
    assert store.idle.wait(10) and not store.failed


@pytest.mark.parametrize("change", ["edited", "replaced", "unchanged"])
@pytest.mark.parametrize("next_text", [None, "中文"])
def test_save_or_close_protects_someone_elses_draft(store, change, next_text):
    submit(store, "می‌روم")
    old = store.path
    info, raw = old.stat(), old.read_bytes()
    if change == "edited":
        record = json.loads(raw)
        record["lines"][0]["text"] = "می‌رود"
        raw = json.dumps(record).encode()
        assert len(raw) == info.st_size
        old.write_bytes(raw)
    elif change == "replaced":
        other = old.with_suffix(".other")
        other.write_bytes(raw)
        other.replace(old)
    os.utime(old, ns=(info.st_atime_ns, info.st_mtime_ns))
    submit(store, next_text)
    if change != "unchanged":
        assert old.read_bytes() == raw
    elif not next_text:
        assert not old.exists()
    if next_text:
        assert json.loads(store.path.read_bytes())["lines"] == [{"text": next_text}]
        submit(store, None)
        assert not store.path.exists()
    assert len(list(store.folder.glob("*.draft"))) == (change != "unchanged")


def test_decline_preserves_an_existing_archive(store):
    submit(store, "ภาษาไทย")
    old = store.path
    raw = old.read_bytes()
    occupied = old.with_suffix(".declined")
    occupied.write_bytes(b"keep me")
    other = vr.Recovery(store.source, vr.file_stamp(store.source))
    assert other.read()
    other.decline()
    assert other.idle.wait(10) and not other.failed
    assert occupied.read_bytes() == b"keep me"
    assert not old.exists() and other.read() is None
    assert [p.read_bytes() for p in store.folder.glob("*.declined") if p != occupied] == [raw]


@pytest.mark.parametrize("link", ["hard", "symbolic"])
def test_draft_link_cannot_retime_another_file(store, link):
    submit(store, "مرحبا")
    other = vr.Recovery(store.source, vr.file_stamp(store.source))
    assert other.read()
    old = store.path
    target = old.rename(old.with_suffix(".owner"))
    if link == "symbolic":
        try:
            old.symlink_to(target)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                pytest.skip("This account cannot create Windows symbolic links.")
            raise
    else:
        old.hardlink_to(target)
    os.utime(target, (1_600_000_000, 1_600_000_000))
    modified = target.stat().st_mtime_ns
    other.decline()
    assert other.idle.wait(10)
    assert target.stat().st_mtime_ns == modified and old.samefile(target)
    assert other.read() is None


def test_equal_replacement_during_prompt_is_not_accepted(store, monkeypatch):
    submit(store, "می‌روم")
    callbacks, applied = [], []
    viewer = SimpleNamespace(
        json_path=store.source, _disk_stamp=vr.file_stamp(store.source), segments=[],
        _ear=None, _cue_drafts=set(), _dirty=False, _closing=False,
        after=lambda delay, cb: callbacks.append(cb) or len(callbacks),
        _apply_edit=lambda *args: applied.append(args),
    )

    def replace(*args, **kwargs):
        other = store.path.with_suffix(".other")
        other.write_bytes(store.path.read_bytes())
        other.replace(store.path)
        return True

    monkeypatch.setattr(vr.messagebox, "askyesno", replace)
    watch = vr.Watch(viewer)
    assert watch.ready.wait(10) and watch.found
    watch.tick()
    deadline = time.monotonic() + 10
    while watch.checking:
        assert time.monotonic() < deadline
        time.sleep(.005)
        callbacks.pop()()
    assert store.path.exists() and not applied and not watch.store.accepted


@pytest.mark.parametrize("failure", ["replaced", "locked"])
def test_retirement_restores_the_held_file(store, monkeypatch, failure):
    submit(store, "viết")
    public = store.path
    expected = public.read_bytes()
    if failure == "replaced":
        expected = b"someone else's data"
        move = vr.publish_new_file

        def swap(src, dst):
            if src == public:
                public.write_bytes(expected)
            move(src, dst)

        monkeypatch.setattr(vr, "publish_new_file", swap)
    else:
        unlink = Path.unlink

        def locked(path, *args, **kwargs):
            if path.suffix == ".hold":
                raise PermissionError
            unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", locked)
    store.submit(None, None)
    assert store.idle.wait(10)
    assert public.read_bytes() == expected
    assert not list(store.folder.glob("*.hold"))


def test_damaged_decline_copy_preserves_original(store, monkeypatch):
    submit(store, "第二章")
    raw = store.path.read_bytes()
    other = vr.Recovery(store.source, vr.file_stamp(store.source))
    assert other.read()
    write = vr.write_atomically

    def damage(path, data, **kwargs):
        stamp = write(path, data, **kwargs)
        Path(path).write_bytes(b"broken")
        return stamp

    monkeypatch.setattr(vr, "write_atomically", damage)
    other.decline()
    assert other.idle.wait(10) and other.failed
    assert store.path.read_bytes() == raw
