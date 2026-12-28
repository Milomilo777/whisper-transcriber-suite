"""A public export must never appear to be the first chunk of the transcript."""
import errno
import os
from pathlib import Path

import pytest

from core import convert, paths


pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX publication without hard links")


@pytest.fixture
def no_links(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, "file system has no hard links")

    monkeypatch.setattr(os, "link", refuse)


@pytest.mark.parametrize("name", ["notes.txt", "یادداشت‌های من.txt", "录音.txt"])
def test_interrupted_copy_never_shows_a_partial_export(tmp_path, monkeypatch, no_links, name):
    source, target = tmp_path / "finished.part", tmp_path / name
    payload = ("یک‌بار 中文\n" * 120_000).encode()
    source.write_bytes(payload)
    fdopen = os.fdopen
    observed = []

    class Interrupted:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def write(self, data):
            self.stream.write(data)
            self.stream.flush()
            observed.append(target.exists())
            raise OSError(errno.ENOSPC, "copy interrupted after one chunk")

    monkeypatch.setattr(os, "fdopen", lambda *a, **kw: Interrupted(fdopen(*a, **kw)))
    with pytest.raises(OSError, match="copy interrupted"):
        convert._install_new_output(str(source), str(target))
    assert observed == [False]
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == payload


def test_copy_loses_name_race_without_replacing_the_winner(tmp_path, monkeypatch, no_links):
    target = tmp_path / "คำบรรยาย.srt"
    publish = paths.publish_new_file
    arrivals = []

    def race(part, final):
        if not arrivals:
            arrivals.append(final)
            final.write_bytes(b"earlier output")
        return publish(part, final)

    monkeypatch.setattr(paths, "publish_new_file", race)
    owned = {}
    actual = Path(convert._publish_new_output(str(target), b"new output", ownership=owned))
    assert arrivals == [target]
    assert target.read_bytes() == b"earlier output"
    assert actual != target and actual.read_bytes() == b"new output"
    assert list(owned) == [str(actual)]
    assert os.path.samestat(owned[str(actual)], actual.stat())
    assert set(tmp_path.iterdir()) == {target, actual}


def test_ordinary_links_do_not_copy(tmp_path, monkeypatch):
    target = tmp_path / "普通.txt"
    monkeypatch.setattr(convert, "_copy_new_output", lambda *args: pytest.fail("unexpected copy"))
    assert convert._publish_new_output(str(target), b"complete") == str(target)
    assert target.read_bytes() == b"complete"


@pytest.mark.parametrize("failed_sync", [False, True])
def test_replaced_private_copy_is_neither_published_nor_erased(
    tmp_path, monkeypatch, no_links, failed_sync,
):
    from core import _checkpoint

    target = tmp_path / "export.txt"
    staged = tmp_path / "source.part"
    stranger = tmp_path / "elsewhere"
    staged.write_bytes(b"correct")
    stranger.write_bytes(b"unrelated")
    replaced = []
    flush = _checkpoint._flush_to_disk

    def exchange(stream):
        flush(stream)
        copy, = tmp_path.glob(".convert-*.part")
        stranger.replace(copy)
        replaced.append(copy)
        if failed_sync:
            raise OSError(errno.EIO, "synthetic sync failure")

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", exchange)
    with pytest.raises(OSError):
        convert._install_new_output(str(staged), str(target))
    assert replaced[0].read_bytes() == b"unrelated"
    assert not target.exists()
    assert staged.read_bytes() == b"correct"


def test_no_exclusive_publish_support_leaves_only_source(tmp_path, monkeypatch, no_links):
    source = tmp_path / "source.part"
    source.write_bytes(b"complete")

    def refuse(part, final):
        raise OSError(errno.ENOTSUP, "no exclusive rename")

    monkeypatch.setattr(paths, "publish_new_file", refuse)
    with pytest.raises(OSError, match="no exclusive rename"):
        convert._install_new_output(str(source), str(tmp_path / "export.txt"))
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == b"complete"


class _NoExclusiveRename:
    """The C library where the volume refuses an exclusive rename, as exFAT and shares do on a Mac."""

    @staticmethod
    def _refuse(*args):
        import ctypes

        ctypes.set_errno(errno.ENOTSUP)
        return -1

    renamex_np = renameat2 = _refuse


@pytest.fixture
def plain_volume(monkeypatch, no_links):
    import ctypes

    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: _NoExclusiveRename)


@pytest.mark.parametrize("name", ["notes.txt", "یادداشت‌های من.txt"])
def test_volume_without_links_and_exclusive_rename_takes_an_output(tmp_path, plain_volume, name):
    target = tmp_path / name
    owned = {}
    assert convert._publish_new_output(str(target), b"complete", ownership=owned) == str(target)
    second = Path(convert._publish_new_output(str(target), b"another"))
    assert target.read_bytes() == b"complete" and second.read_bytes() == b"another"
    assert set(tmp_path.iterdir()) == {target, second}
    assert os.path.samestat(owned[str(target)], target.stat())


def test_plain_volume_never_replaces_an_existing_file(tmp_path, plain_volume):
    part, final = tmp_path / "a.part", tmp_path / "a.txt"
    part.write_bytes(b"new")
    final.write_bytes(b"")
    with pytest.raises(FileExistsError):
        paths.publish_new_file(part, final)
    assert final.read_bytes() == b"" and part.read_bytes() == b"new"


def test_plain_volume_leaves_no_empty_file_after_a_failed_rename(tmp_path, monkeypatch, plain_volume):
    part, final = tmp_path / "a.part", tmp_path / "a.txt"
    part.write_bytes(b"new")

    def refuse(src, dst):
        raise OSError(errno.EIO, "share went away")

    monkeypatch.setattr(os, "rename", refuse)
    with pytest.raises(OSError, match="share went away"):
        paths.publish_new_file(part, final)
    assert not final.exists() and part.read_bytes() == b"new"


def test_a_file_id_that_comes_with_the_first_bytes_is_no_exchange(tmp_path, monkeypatch, plain_volume):
    """exFAT on a Mac: an empty file has another ID than the same file with content."""
    fstat, seen = os.fstat, []

    def late_id(fd):
        now = fstat(fd)
        if now.st_size or not seen:
            seen.append(now.st_size)
        return now if now.st_size else os.stat_result((*now[:1], now.st_ino + 1, *now[2:]))

    monkeypatch.setattr(convert.os, "fstat", late_id)
    target = tmp_path / "a.txt"
    assert convert._publish_new_output(str(target), b"complete") == str(target)
    assert list(tmp_path.iterdir()) == [target]
