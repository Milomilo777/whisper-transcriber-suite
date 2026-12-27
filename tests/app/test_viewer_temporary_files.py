"""A temporary viewer name may have new contents by the time it is retired."""
import os
from pathlib import Path
import threading
import time
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_exports as exports, viewer_sound as sound
from tests.timing import HANG_TIMEOUT


def next_tick(path):
    """Wait until the file system gives a later ctime than that of ``path``. The kernel sets it
    from a clock with steps of some milliseconds; an edit in the same step cannot be seen."""
    if os.name == "nt":  # stat gives the creation time here; the change time has steps of up to 16 ms
        time.sleep(0.05)
        return
    fresh, start = path.with_name("tick"), time.monotonic()
    fresh.touch()
    while fresh.stat().st_ctime_ns <= path.stat().st_ctime_ns:
        assert time.monotonic() - start < HANG_TIMEOUT
        time.sleep(0.001)
        fresh.write_bytes(b"x")
    fresh.unlink()


def change(path, kind):
    if kind == "same":
        return
    other = path.with_name("می‌ماند.txt")
    old = path.stat()
    data = b"mine" if kind == "clone" else b"keep"
    if kind == "edit":
        next_tick(path)
        path.write_bytes(data)
    elif kind == "link":
        other.write_bytes(data)
        link = path.with_name("連結")
        try:
            link.symlink_to(other)
        except OSError as exc:
            pytest.skip(f"symlink unavailable: {exc}")
        os.replace(link, path)
        return
    else:
        other.write_bytes(data)
        os.replace(other, path)
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))


@pytest.mark.parametrize("kind", ["same", "swap", "edit", "link", "clone"])
@pytest.mark.parametrize("retry", [False, True])
def test_export_never_installs_or_removes_another_stage(tmp_path, monkeypatch, kind, retry):
    target = tmp_path / "我的.json"
    target.write_bytes(b"base")
    replace = os.replace
    stages = []

    def publish(src, dst):
        if Path(dst) == target and not stages:
            stages.append(Path(src))
            change(stages[0], kind)
            if retry:
                raise PermissionError("busy")
            raise OSError("full")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", publish)
    try:
        exports.write_atomically(str(target), b"mine", exports.file_stamp(str(target)))
    except (OSError, exports.ChangedWhileBuilding):
        assert kind != "same" or not retry
    else:
        assert kind == "same" and retry
    assert target.read_bytes() == (b"mine" if retry and kind == "same" else b"base")
    if kind == "same":
        assert not stages[0].exists()
    else:
        assert stages[0].read_bytes() == (b"mine" if kind == "clone" else b"keep")
        assert stages[0].is_symlink() == (kind == "link")


@pytest.mark.skipif(os.name == "nt", reason="POSIX hard-link publication")
def test_linked_export_cleanup_recognises_a_new_entry(tmp_path, monkeypatch):
    target = tmp_path / "out.txt"
    original = os.link
    stages = []

    def publish(src, dst):
        original(src, dst)
        stages.append(Path(src))
        change(stages[0], "swap")

    monkeypatch.setattr(os, "link", publish)
    exports.write_atomically(str(target), b"mine", create_only=True)
    assert target.read_bytes() == b"mine"
    assert stages[0].read_bytes() == b"keep"


@pytest.mark.parametrize("kind", ["same", "swap", "edit", "link", "clone"])
@pytest.mark.parametrize("when", ["duration", "close"])
def test_audio_cleanup_removes_just_the_decoded_copy(tmp_path, monkeypatch, kind, when):
    copied = tmp_path / "聲音.wav"
    copied.write_bytes(b"mine")
    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", lambda *a, **kw: copied)
    monkeypatch.setattr(sound, "direct_duration", lambda *_: 0)
    monkeypatch.setattr(sound, "scratch_dir", lambda: tmp_path)
    if when == "duration":
        def failed(*_):
            change(copied, kind)
            raise OSError("not audio")

        monkeypatch.setattr(sound, "_duration", failed)
        with pytest.raises(OSError, match="not audio"):
            sound.prepare("sample", 0, threading.Event())
    else:
        threads = []

        def remember_thread(*_):
            threads.append(threading.current_thread())
            return 1000

        monkeypatch.setattr(sound, "_duration", remember_thread)
        monkeypatch.setattr(sound, "SoundPlayer", Mock)
        player = sound.Playback()
        player.open("sample", 0, 0)
        player.play()
        assert player.ready.wait(10)
        try:
            change(copied, kind)
        finally:
            player.close()
            threads[0].join(timeout=10)
            assert not threads[0].is_alive()
    if kind == "same":
        assert not copied.exists()
    else:
        assert copied.read_bytes() == (b"mine" if kind == "clone" else b"keep")
        assert copied.is_symlink() == (kind == "link")


def test_an_audio_route_back_to_the_source_is_never_temporary(tmp_path, monkeypatch):
    source = tmp_path / "گفت‌وگو.wav"
    source.write_bytes(b"original")
    monkeypatch.setattr(sound, "direct_duration", lambda *_: 0)
    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", lambda *a, **kw: source)
    monkeypatch.setattr(sound, "_duration", Mock(side_effect=OSError("unreadable")))
    with pytest.raises(OSError):
        sound.prepare(str(source), 0, threading.Event())
    assert source.read_bytes() == b"original"


def test_large_edit_between_samples_is_not_unlinked(tmp_path, monkeypatch):
    copied = tmp_path / "می‌ماند.wav"
    with copied.open("wb") as stream:
        stream.truncate(8 * 1024**2)
    stamp = copied.stat()
    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", lambda *a, **kw: copied)
    monkeypatch.setattr(sound, "direct_duration", lambda *_: 0)

    def failed(*_):
        next_tick(copied)
        with copied.open("r+b") as stream:
            stream.seek(2 * 1024**2)
            stream.write(b"keep")
        os.utime(copied, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        raise OSError("test")

    monkeypatch.setattr(sound, "_duration", failed)
    with pytest.raises(OSError, match="test"):
        sound.prepare("test", 0, threading.Event())
    with copied.open("rb") as stream:
        stream.seek(2 * 1024**2)
        assert stream.read(4) == b"keep"


@pytest.mark.parametrize("collision", [False, True])
@pytest.mark.parametrize("kind", ["swap", "clone"])
def test_replacement_during_retirement_is_restored(tmp_path, monkeypatch, collision, kind):
    target = tmp_path / "lesson.srt"
    target.write_bytes(b"already present")
    rename = os.rename
    held = []

    def exchange(src, dst):
        if Path(src).name.endswith(".part") and Path(dst).parent.name.startswith(".hold-"):
            held.append(Path(src))
            change(Path(src), kind)
            rename(src, dst)
            if collision:
                Path(src).write_bytes(b"late")
            return
        return rename(src, dst)

    monkeypatch.setattr(os, "rename", exchange)
    with pytest.raises(FileExistsError):
        exports.write_atomically(str(target), b"mine", create_only=True)
    assert target.read_bytes() == b"already present"
    replaced = b"mine" if kind == "clone" else b"keep"
    assert held and held[0].read_bytes() == (b"late" if collision else replaced)
    assert [p.read_bytes() for p in tmp_path.glob(".hold-*/file")] == ([replaced] if collision else [])
