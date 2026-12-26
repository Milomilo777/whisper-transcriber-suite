import json
import os
import time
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
        watch.tick()
        deadline = time.monotonic() + 5
        while watch.checking:
            assert time.monotonic() < deadline
            time.sleep(.005)
            callbacks.pop()()
        assert watch.store.idle.wait(5)
    assert len(asked) == 1
    assert viewer.segments == json.loads(source.read_bytes())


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
