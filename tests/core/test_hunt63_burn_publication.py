"""A long encode must not replace someone else's completed video."""
from pathlib import Path

from app.services.subbed_video import subbed_output_path
from core import burn_subs


def test_picker_target_replaced_just_before_rename_is_restored(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr("core.paths.keeps_file_identity", lambda _: False)
    path = tmp_path / "film.mp4"
    path.write_bytes(b"approved")
    target = burn_subs.manual_target(str(path))
    staged = tmp_path / "staged.mp4"
    staged.write_bytes(b"new encode")
    rename = os.rename

    def replace_first(source, destination):
        if source == str(path):
            other = tmp_path / "other.mp4"
            other.write_bytes(b"restored")
            os.utime(other, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
            other.replace(path)
        return rename(source, destination)

    monkeypatch.setattr(os, "rename", replace_first)
    result = burn_subs._publish_burn(str(staged), str(path), False, manual_target=target)
    assert path.read_bytes() == b"restored"
    assert Path(result).read_bytes() == b"new encode"
    assert not list(tmp_path.glob(".previous-*"))


def test_changed_placeholder_survives_successful_burn(tmp_path, monkeypatch):
    video = tmp_path / "Talk.mp4"
    video.write_bytes(b"download")
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_produced", set())
    monkeypatch.setattr(burn_subs, "_reserved", {})
    reserved = subbed_output_path(str(video))

    def encode(cmd, **kwargs):
        other = tmp_path / "other.mp4"
        other.write_bytes(b"other finished video")
        other.replace(reserved)
        Path(cmd[-1]).write_bytes(b"new encode")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    result = burn_subs.burn(str(video), str(srt), reserved, placeholder=reserved)

    assert Path(reserved).read_bytes() == b"other finished video"
    assert Path(result).read_bytes() == b"new encode"
    assert not burn_subs.is_reserved(reserved)


def test_replaced_empty_reservation_is_not_released(tmp_path):
    path = burn_subs.reserve_output_path(str(tmp_path / "Talk-subbed.mp4"))
    other = tmp_path / "empty.mp4"
    other.touch()
    other.replace(path)
    burn_subs.release_reserved_path(path)
    assert Path(path).exists()
    assert not burn_subs.is_reserved(path)


def test_late_collision_during_burn_retry_and_salvage(tmp_path, monkeypatch):
    from core import convert

    video = tmp_path / "Talk.mp4"
    video.write_bytes(b"source")
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nTalk\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"new"))
    reserved = subbed_output_path(str(video))
    install = convert._install_new_output
    attempts = []

    def race(source, target, **kwargs):
        assert Path(source).read_bytes() == b"new"
        assert burn_subs.is_own_output(target)
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("busy")
        if len(attempts) in (2, 3):
            Path(target).write_bytes(b"other")
        return install(source, target, **kwargs)

    monkeypatch.setattr(convert, "_install_new_output", race)
    result = burn_subs.burn(str(video), str(srt), reserved, placeholder=reserved)
    assert attempts[:2] == [reserved, reserved]
    assert len(attempts) == 4
    assert all(Path(p).read_bytes() == b"other" for p in attempts[1:3])
    assert not any(burn_subs.is_reserved(p) for p in attempts)
    assert not any(burn_subs.is_own_output(p) for p in attempts[1:3])
    assert Path(result).read_bytes() == b"new"
    assert burn_subs.is_own_output(result)
    assert not list((tmp_path / "journal").iterdir())


def test_replacement_at_placeholder_removal_is_restored(tmp_path, monkeypatch):
    import os

    path = burn_subs.reserve_output_path(str(tmp_path / "Talk-subbed.mp4"))
    original = os.rename

    def replace_first(source, target):
        if source == path:
            restored = tmp_path / "restore.mp4"
            restored.write_bytes(b"other video")
            restored.replace(path)
        return original(source, target)

    monkeypatch.setattr(os, "rename", replace_first)
    burn_subs.release_reserved_path(path)
    assert Path(path).read_bytes() == b"other video"
    assert not burn_subs.is_reserved(path)


def test_exclusive_copy_failure_keeps_complete_burn_and_journal(tmp_path, monkeypatch):
    import errno
    import pytest
    from core import convert

    video = tmp_path / "Talk.mp4"
    video.write_bytes(b"source")
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nTalk\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"new"))
    monkeypatch.setattr(convert, "_IS_WINDOWS", False)

    def no_link(*args):
        raise OSError(errno.ENOTSUP, "no links")

    def full(*args):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(convert.os, "link", no_link)
    monkeypatch.setattr(convert, "_copy_new_output", full)
    reserved = subbed_output_path(str(video))
    with pytest.raises(OSError, match="full"):
        burn_subs.burn(str(video), str(srt), reserved, placeholder=reserved)
    staged, = tmp_path.glob(".burn-*.mp4")
    assert staged.read_bytes() == b"new"
    assert list((tmp_path / "journal").glob("*.json"))
    assert str(staged) not in burn_subs.sweep_stale_burns()
    assert staged.read_bytes() == b"new"


def test_replacement_before_digest(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr("core.paths.keeps_file_identity", lambda _: False)
    path = tmp_path / "می‌روم.mp4"
    path.write_bytes(b"approved")
    target = burn_subs.manual_target(str(path))
    staged = tmp_path / "staged.mp4"
    staged.write_bytes(b"new encode")

    def replace_first(name, mode):
        if name == str(path):
            other = tmp_path / "other.mp4"
            other.write_bytes(b"restored")
            os.utime(other, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns))
            other.replace(path)
        return open(name, mode)

    monkeypatch.setattr(burn_subs, "open", replace_first, raising=False)
    result = burn_subs._publish_burn(str(staged), str(path), False, manual_target=target)
    assert path.read_bytes() == b"restored"
    assert Path(result).read_bytes() == b"new encode"


def test_rewrite_during_encode(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr("core.paths.keeps_file_identity", lambda _: False)
    path = tmp_path / "film.mp4"
    path.write_bytes(b"approved")
    target = burn_subs.manual_target(str(path))
    video = tmp_path / "video.mp4"
    video.write_bytes(b"source")
    srt = tmp_path / "film.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n中文\n", encoding="utf-8")
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "probe_media", lambda _: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "bundled_binary", lambda name: name)

    def encode(cmd, **kw):
        stamp = path.stat()
        path.write_bytes(b"restored")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        Path(cmd[-1]).write_bytes(b"new")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    result = burn_subs.burn(str(video), str(srt), str(path), manual_target=target)
    assert path.read_bytes() == b"restored"
    assert Path(result).read_bytes() == b"new"


def test_arrival_after_install(tmp_path, monkeypatch):
    path = tmp_path / "می‌روم.mp4"
    staged = tmp_path / "stage.mp4"
    staged.write_bytes(b"encode")
    other = tmp_path / "中文.mp4"
    other.write_bytes(b"user recording")
    install = burn_subs._publish_manual

    def replace_after(*args):
        installed = install(*args)
        other.replace(path)
        return installed

    monkeypatch.setattr(burn_subs, "_publish_manual", replace_after)
    burn_subs._publish_burn(str(staged), str(path), False, burn_subs.manual_target(str(path)))
    assert not burn_subs.is_own_output(str(path))


def test_rewrite_after_picker(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.setattr("core.paths.keeps_file_identity", lambda _: False)
    path = tmp_path / "中文.mp4"
    path.write_bytes(b"approved")
    stamp = path.stat()
    target = burn_subs.manual_target(str(path))
    time.sleep(0.04)
    path.write_bytes(b"restored")
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    staged = tmp_path / "stage.mp4"
    staged.write_bytes(b"new")
    result = burn_subs._publish_burn(str(staged), str(path), False, target)
    assert path.read_bytes() == b"restored"
    assert Path(result).read_bytes() == b"new"


def test_own_copied_video(tmp_path, monkeypatch):
    import errno
    from core import convert

    def unsupported(*args):
        raise OSError(errno.EPERM, "links unavailable")

    monkeypatch.setattr(convert, "_IS_WINDOWS", False)
    monkeypatch.setattr(convert.os, "link", unsupported)
    staged = tmp_path / "stage.mp4"
    staged.write_bytes(b"encode")
    dest = str(tmp_path / "中文.mp4")
    burn_subs._publish_burn(str(staged), dest, False, burn_subs.manual_target(dest))
    assert burn_subs.is_own_output(dest)
