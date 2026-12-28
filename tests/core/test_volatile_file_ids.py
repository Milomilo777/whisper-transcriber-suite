"""FAT32 and exFAT number a file by its directory entry, so a rename gives it another ID."""
from __future__ import annotations

import errno
import os
import zlib
from types import SimpleNamespace

import pytest

from core import _checkpoint, burn_subs, convert, paths
from core import transcriber as tr
from core.server.mcp_files import opened_path

SEGMENTS = [{"start": 0.0, "end": 1.0, "text": "hello"}, {"start": 1.0, "end": 2.0, "text": "world"}]


@pytest.fixture
def entry_ids(monkeypatch):
    """Derive st_ino from the name, as those volumes do, and refuse hard links."""
    real = {name: getattr(os, name) for name in ("stat", "lstat", "fstat")}

    def renumber(info, path):
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        name = os.path.normcase(os.path.abspath(os.fsdecode(path))).replace("\\\\?\\", "")
        return SimpleNamespace(**{**fields, "st_ino": zlib.crc32(name.encode("utf-8", "surrogatepass")) + 1})

    def fstat(fd):
        info = real["fstat"](fd)
        try:
            return renumber(info, opened_path(fd))
        except (OSError, ValueError):
            return info

    def by_path(name):
        def stat(path, *args, **kwargs):
            info = real[name](path, *args, **kwargs)
            return renumber(info, path) if isinstance(path, (str, os.PathLike)) else info
        return stat

    def no_links(*_args, **_kwargs):
        raise OSError(errno.EPERM, "no hard links")

    monkeypatch.setattr(os, "stat", by_path("stat"))
    monkeypatch.setattr(os, "lstat", by_path("lstat"))
    monkeypatch.setattr(os, "fstat", fstat)
    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(paths, "keeps_file_identity", lambda _path: False)
    monkeypatch.setattr(_checkpoint, "keeps_file_identity", lambda _path: False)


def _export(tmp_path, formats=("srt", "json", "txt"), **kwargs):
    return tr._write_outputs(str(tmp_path / "talk"), SEGMENTS, str(tmp_path / "talk.wav"), list(formats),
                             template="{base}.{ext}", **kwargs)


def test_exports_stay_beside_the_recording(tmp_path, entry_ids):
    written = _export(tmp_path, chapters=[{"title": "Start", "start": 0.0, "end": 2.0}])
    assert sorted(os.path.basename(p) for p in written) == [
        "talk.chapters.json", "talk.json", "talk.srt", "talk.txt"]
    assert written.failure is None  # type: ignore[attr-defined]


def test_an_export_replaced_by_another_program_is_still_noticed(tmp_path, entry_ids, monkeypatch):
    install = convert._install_new_output

    def replaced(staged, target, **kwargs):
        moved = install(staged, target, **kwargs)
        if target.endswith(".srt"):
            info, size = os.stat(target), os.path.getsize(target)
            with open(target, "wb") as other:
                other.write(b"x" * size)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
        return moved

    monkeypatch.setattr(convert, "_install_new_output", replaced)
    written = _export(tmp_path)
    assert [name for name, _ in written.errors] == ["srt"]  # type: ignore[attr-defined]


def test_the_team_document_is_replaced_in_place(tmp_path, entry_ids):
    pytest.importorskip("docx")
    (tmp_path / "talk.wav").write_bytes(b"recording")
    first, second = (_export(tmp_path, ["smtv_docx"], lang="en") for _ in range(2))
    assert first == second and second.failure is None  # type: ignore[attr-defined]


def test_the_recorded_owner_matches_the_file_afterwards(tmp_path, entry_ids):
    owned: dict[str, os.stat_result] = {}
    path = convert._publish_new_output(str(tmp_path / "a much longer name than before.srt"), b"text", ownership=owned)
    assert os.path.samestat(owned[path], os.stat(path))
    convert._retire_unchanged(path, owned[path])
    assert not list(tmp_path.iterdir())


def test_retiring_a_file_edited_meanwhile_gives_it_back(tmp_path, entry_ids):
    path = tmp_path / "talk.srt"
    path.write_bytes(b"ours")
    owned = os.stat(path)
    path.write_bytes(b"edited")
    convert._retire_unchanged(str(path), owned)
    assert path.read_bytes() == b"edited"


def test_burned_video_replaces_the_approved_file(tmp_path, entry_ids):
    target, staged = tmp_path / "movie-subbed.mp4", tmp_path / ".burn-1.mp4"
    target.write_bytes(b"earlier video")
    approved = burn_subs.manual_target(str(target))
    staged.write_bytes(b"new video")
    assert burn_subs._publish_burn(str(staged), str(target), False, approved) == str(target)
    assert target.read_bytes() == b"new video"
    # Only Windows moves the staged file; elsewhere the burn that made it removes it afterwards.
    if os.name != "nt":
        staged.unlink()
    assert [p.name for p in tmp_path.iterdir()] == [target.name]


def test_a_checkpoint_survives_a_new_file_number_after_reconnecting(tmp_path, monkeypatch):
    media = tmp_path / "talk.wav"
    media.write_bytes(b"recording")
    info = os.stat(media)
    data = {"schema_version": _checkpoint.SCHEMA_VERSION, "source_path": str(media),
            "source_size": info.st_size, "source_mtime": info.st_mtime,
            "source_file_stamp": [info.st_dev, info.st_ino + 1, info.st_mtime_ns]}
    monkeypatch.setattr(_checkpoint, "keeps_file_identity", lambda _path: True)
    assert "identity has changed" in _checkpoint.media_identity_problem(data)
    assert _checkpoint.matching_resume_source(data, str(media)) is None
    monkeypatch.setattr(_checkpoint, "keeps_file_identity", lambda _path: False)
    assert _checkpoint.media_identity_problem(data) == ""
    assert _checkpoint.matching_resume_source(data, str(media)) is not None
    data["source_file_stamp"][2] += 100
    assert _checkpoint.media_identity_problem(data)


def test_only_a_rounded_time_is_forgiven_and_only_without_lasting_ids(tmp_path, monkeypatch):
    path = tmp_path / "talk.srt"
    path.write_bytes(b"text")
    now = os.stat(path)

    def seen(**changes):
        fields = {name: getattr(now, name) for name in ("st_dev", "st_ino", "st_size", "st_mtime_ns")}
        return SimpleNamespace(**{**fields, **changes})

    rounded = seen(st_ino=now.st_ino + 1, st_mtime_ns=now.st_mtime_ns - 1_900_000_000)
    monkeypatch.setattr(paths, "keeps_file_identity", lambda _path: True)
    assert paths.settled_stat(str(path), seen()) is not None
    assert paths.settled_stat(str(path), rounded) is None
    monkeypatch.setattr(paths, "keeps_file_identity", lambda _path: False)
    assert paths.settled_stat(str(path), rounded) is not None
    assert paths.settled_stat(str(path), seen(st_size=5)) is None
    assert paths.settled_stat(str(path), seen(st_mtime_ns=now.st_mtime_ns - 3_000_000_000)) is None


def test_a_trusted_volume_really_keeps_the_id(tmp_path):
    before = tmp_path / "x.part"
    before.write_bytes(b"text")
    number = os.stat(before).st_ino
    after = tmp_path / ("a much longer name than before " * 3 + ".txt")
    os.rename(before, after)
    if paths.keeps_file_identity(str(after)):
        assert os.stat(after).st_ino == number


@pytest.fixture
def two_ids(entry_ids, monkeypatch):
    """An SMB share on a Mac named an open Persian file by another ID than the same file by path."""
    fstat = os.fstat

    def second_id(fd):
        info = fstat(fd)
        info.st_ino += not os.path.basename(opened_path(fd)).isascii()
        return info

    monkeypatch.setattr(os, "fstat", second_id)


NAMES = pytest.mark.parametrize("name", ["آب.srt", "é.txt", "plain.txt"])


@NAMES
def test_a_viewer_export_and_a_live_save_arrive_whole(tmp_path, two_ids, name):
    from app.dialogs import viewer_exports
    from app.widgets import live_tab

    target = tmp_path / name
    viewer_exports.write_atomically(str(target), b"complete", create_only=True)
    with pytest.raises(FileExistsError):
        viewer_exports.write_atomically(str(target), b"another", create_only=True)
    live = tmp_path / ("live-" + name)
    assert live_tab._save_text_atomically(str(live), "text") == str(live)
    assert target.read_bytes() == b"complete" and live.read_bytes() == b"text"
    assert sorted(os.listdir(tmp_path)) == sorted([name, live.name])


@pytest.mark.skipif(os.name != "posix", reason="Windows publishes with a rename")
@NAMES
def test_a_share_with_two_ids_for_one_name_gets_one_output(tmp_path, two_ids, name):
    target = tmp_path / name
    owned = {}
    assert convert._publish_new_output(str(target), b"complete", ownership=owned) == str(target)
    assert os.listdir(tmp_path) == [name] and target.read_bytes() == b"complete"


@pytest.mark.skipif(os.name != "posix", reason="Windows publishes with a rename")
def test_a_full_disk_keeps_no_hidden_copy(tmp_path, entry_ids, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(paths, "publish_new_file", full)
    monkeypatch.setattr(convert.tempfile, "mkdtemp", full)
    with pytest.raises(OSError, match="disk full"):
        convert._publish_new_output(str(tmp_path / "talk.srt"), b"complete")
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("complete", [False, "whole length", True])
def test_a_viewer_export_on_a_full_disk_leaves_nothing(tmp_path, monkeypatch, complete):
    from app.dialogs import viewer_exports

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    def flush(stream):
        if complete is not True:
            if complete:  # a share may keep the length without the bytes
                stream.seek(0)
                stream.write(bytes(8))
            else:
                stream.truncate(3)
            full()

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", flush)
    monkeypatch.setattr(viewer_exports.tempfile, "mkdtemp", full)
    monkeypatch.setattr(os, "link", full)
    monkeypatch.setattr(os, "rename", full)
    with pytest.raises(OSError, match="disk full"):
        viewer_exports.write_atomically(str(tmp_path / "talk.srt"), b"complete", create_only=True)
    assert os.listdir(tmp_path) == []


def test_a_viewer_export_leaves_nothing_where_a_rename_changes_the_id(tmp_path, entry_ids):
    from app.dialogs import viewer_exports

    part = tmp_path / ".viewer-1.part"
    part.write_bytes(b"complete")
    viewer_exports.retire_temporary(part, os.lstat(part), digest=viewer_exports.hashlib.sha256(b"complete").digest())
    assert os.listdir(tmp_path) == []


def test_a_foreign_file_goes_back_where_links_do_not_exist(tmp_path, entry_ids):
    from app.dialogs import viewer_exports

    part = tmp_path / ".viewer-1.part"
    part.write_bytes(b"stranger")
    viewer_exports.retire_temporary(part, os.lstat(part), digest=viewer_exports.hashlib.sha256(b"complete").digest())
    assert os.listdir(tmp_path) == [part.name] and part.read_bytes() == b"stranger"


def test_a_disk_too_full_for_the_probe_leaves_nothing(tmp_path, entry_ids, monkeypatch):
    """The holding folder fits, its probe does not: nothing may have been moved by then."""
    from app.dialogs import viewer_exports

    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(viewer_exports, "_move_changes_id", full)
    monkeypatch.setattr(paths, "publish_new_file", full)
    monkeypatch.setattr(os, "link", full)
    if os.name == "nt":
        monkeypatch.setattr(os, "rename", full)
    with pytest.raises(OSError, match="disk full"):
        viewer_exports.write_atomically(str(tmp_path / "talk.srt"), b"complete", create_only=True)
    assert os.listdir(tmp_path) == []


def test_a_live_save_where_opening_a_file_changes_its_id(tmp_path, entry_ids, monkeypatch):
    """As on an SMB share on a Mac: the ID by path was another one after the first read."""
    from app.widgets import live_tab

    lstat, read = os.lstat, []

    def after_open(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        info.st_ino += bool(read)
        return info

    stamp = live_tab.viewer_exports.file_stamp
    monkeypatch.setattr(os, "lstat", after_open)
    monkeypatch.setattr(live_tab.viewer_exports, "file_stamp", lambda path, raw=None: (read.append(path), stamp(path, raw))[1])
    target = tmp_path / "آب.txt"
    assert live_tab._save_text_atomically(str(target), "text") == str(target)
    chosen = live_tab._save_revision(str(target))
    assert live_tab._save_text_atomically(str(target), "again", previous=chosen) == str(target)
    assert os.listdir(tmp_path) == [target.name] and target.read_bytes() == b"again"
