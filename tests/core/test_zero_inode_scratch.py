"""A fresh-download scratch folder is cleaned up on a volume that reports no file IDs.

Some FAT/exFAT and network drives answer every stat call with inode 0, so a file ID cannot say whether
a folder is still the one the app made. The scratch folder then carries a private marker written when
it was created; the app removes the folder only while that marker is intact, in a folder that holds
nothing but its payload. Everything the app cannot prove is its own stays.
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import verified_download as vd

REASON = vd.PartIdentityError("No stable file ID")


@pytest.fixture
def no_file_ids(monkeypatch):
    """Every stat call reports inode 0, as those volumes do."""
    real_stat, real_lstat = os.stat, os.lstat

    def zeroed(info):
        values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        values["st_ino"] = 0
        return SimpleNamespace(**values)

    monkeypatch.setattr(os, "lstat", lambda *a, **kw: zeroed(real_lstat(*a, **kw)))
    monkeypatch.setattr(os, "stat", lambda *a, **kw: zeroed(real_stat(*a, **kw)))


def marker_files(folder: Path) -> list[Path]:
    return [child for child in folder.iterdir() if child.name != "payload"]


def test_the_emulation_really_hides_file_ids(tmp_path, no_file_ids):
    """Control: without this fixture's effect the other tests would prove nothing."""
    (tmp_path / "a").write_bytes(b"x")
    assert (tmp_path / "a").lstat().st_ino == 0 and tmp_path.lstat().st_ino == 0


def test_scratch_is_removed_after_the_download_when_the_volume_has_no_file_ids(tmp_path, no_file_ids):
    part = tmp_path / "test.part"
    with vd.fresh_part(part, REASON) as payload:
        payload.write_bytes(b"unfinished data")
        folder = payload.parent
    assert not folder.exists()
    assert list(tmp_path.iterdir()) == []


def test_scratch_is_removed_when_only_the_folder_reports_no_id(tmp_path, monkeypatch):
    plain_dir_stat = vd._plain_dir_stat

    def without_id(path):
        info = plain_dir_stat(path)
        return None if info is None else SimpleNamespace(st_ino=0, st_dev=info.st_dev)

    monkeypatch.setattr(vd, "_plain_dir_stat", without_id)
    with vd.fresh_part(tmp_path / "test.part", REASON) as payload:
        payload.write_bytes(b"unfinished data")
    assert not payload.exists() and not payload.parent.exists()


def test_scratch_without_a_payload_is_removed_too(tmp_path, no_file_ids):
    with vd.fresh_part(tmp_path / "test.part", REASON) as payload:
        folder = payload.parent
    assert not folder.exists()


def test_a_crashed_scratch_folder_is_swept_on_a_volume_without_file_ids(tmp_path, no_file_ids):
    part = tmp_path / "test.part"
    crashed = vd.fresh_part(part, REASON)
    payload = crashed.__enter__()  # never left: the process "died" here
    payload.write_bytes(b"old bytes")
    other = vd.fresh_part(tmp_path / "other.part", REASON)
    other_payload = other.__enter__()
    other_payload.write_bytes(b"another download's bytes")
    vd.sweep_fresh_parts(part)
    assert not payload.parent.exists()
    assert other_payload.read_bytes() == b"another download's bytes"
    crashed.__exit__(None, None, None)
    other.__exit__(None, None, None)
    assert not other_payload.parent.exists()


def test_a_replacement_folder_is_never_cleaned_as_the_apps_own(tmp_path, no_file_ids):
    part = tmp_path / "test.part"
    moved = tmp_path / "moved"
    with vd.fresh_part(part, REASON) as payload:
        payload.write_bytes(b"scratch bytes")
        folder = payload.parent
        folder.rename(moved)
        folder.mkdir()
        (folder / "payload").write_bytes(b"somebody else's file")
    assert (folder / "payload").read_bytes() == b"somebody else's file"
    assert (moved / "payload").read_bytes() == b"scratch bytes"


def test_a_marker_copied_into_another_folder_does_not_make_it_the_apps_own(tmp_path, no_file_ids):
    """The marker names the folder it was written for, so a copy elsewhere proves nothing."""
    part = tmp_path / "test.part"
    with vd.fresh_part(part, REASON) as payload:
        folder = payload.parent
        (marker,) = marker_files(folder)
        lookalike = tmp_path / (folder.name[:-8] + "abcdefgh")
        lookalike.mkdir()
        shutil.copy(marker, lookalike / marker.name)
        (lookalike / "payload").write_bytes(b"not ours")
        vd.sweep_fresh_parts(part)
        assert (lookalike / "payload").read_bytes() == b"not ours"


def test_a_folder_that_never_got_a_marker_is_kept(tmp_path, no_file_ids):
    """What an older version, a user or a sync tool left behind has no marker: no proof, no removal."""
    part = tmp_path / "test.part"
    with vd.fresh_part(part, REASON) as payload:
        folder = payload.parent
        stray = tmp_path / (folder.name[:-8] + "abcdefgh")
        stray.mkdir()
        (stray / "payload").write_bytes(b"unmarked bytes")
        vd.sweep_fresh_parts(part)
        assert (stray / "payload").read_bytes() == b"unmarked bytes"


def test_a_marked_folder_with_other_files_keeps_everything(tmp_path, no_file_ids):
    part = tmp_path / "test.part"
    with vd.fresh_part(part, REASON) as payload:
        payload.write_bytes(b"scratch bytes")
        (payload.parent / "user-data").write_bytes(b"keep")
        vd.sweep_fresh_parts(part)
        assert payload.read_bytes() == b"scratch bytes"
        assert (payload.parent / "user-data").read_bytes() == b"keep"
        folder = payload.parent
    assert (folder / "user-data").read_bytes() == b"keep" and (folder / "payload").exists()


@pytest.mark.parametrize("damage", [
    pytest.param(b"", id="empty"),
    pytest.param(b"not json", id="invalid-json"),
    pytest.param(json.dumps({"name": "other", "token": "0" * 32}).encode(), id="wrong-folder"),
    pytest.param(json.dumps({"name": None, "token": "short"}).encode(), id="malformed"),
])
def test_a_forged_or_damaged_marker_is_not_proof(tmp_path, no_file_ids, damage):
    # Let pytest clean each tmp_path after real file IDs are restored. POSIX
    # rmtree compares lstat with fstat, which still sees the real inode.
    part = tmp_path / "test.part"
    with vd.fresh_part(part, REASON) as payload:
        payload.write_bytes(b"scratch bytes")
        (marker,) = marker_files(payload.parent)
        marker.write_bytes(damage)
        vd.sweep_fresh_parts(part)
        assert payload.read_bytes() == b"scratch bytes"
    assert payload.exists(), "the app's own cleanup needs its intact marker as well"
    assert payload.read_bytes() == b"scratch bytes"
    assert marker.read_bytes() == damage


def test_a_payload_replaced_during_the_cleanup_is_kept(tmp_path, no_file_ids, monkeypatch):
    part = tmp_path / "test.part"
    part_stat = vd.part_stat
    with vd.fresh_part(part, REASON) as payload:
        payload.write_bytes(b"scratch")
        looks = 0

        def replacing(path, **kwargs):
            nonlocal looks
            info = part_stat(path, **kwargs)
            if path == payload and info is not None:
                looks += 1
                if looks == 1:
                    payload.write_bytes(b"a different, longer file written in between")
            return info

        with monkeypatch.context() as patch:
            patch.setattr(vd, "part_stat", replacing)
            vd.sweep_fresh_parts(part)
        assert payload.read_bytes() == b"a different, longer file written in between"


def test_a_hard_linked_payload_is_kept(tmp_path, no_file_ids):
    part = tmp_path / "test.part"
    original = tmp_path / "somebody-elses-file"
    original.write_bytes(b"keep linked bytes")
    with vd.fresh_part(part, REASON) as payload:
        try:
            payload.hardlink_to(original)
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"hard links are not available here: {exc}")
        vd.sweep_fresh_parts(part)
        assert payload.read_bytes() == b"keep linked bytes"
    assert original.read_bytes() == b"keep linked bytes"


def test_a_volume_with_file_ids_still_needs_no_marker(tmp_path):
    with vd.fresh_part(tmp_path / "test.part", REASON) as payload:
        payload.write_bytes(b"scratch bytes")
        assert marker_files(payload.parent) == []
    assert not payload.parent.exists()
