"""Compare the update message with the downloader a subsequent job receives."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import yt_dlp_update as updater


def _version(path):
    return tuple(map(int, Path(path).read_text(encoding="ascii").split(".")))


@pytest.fixture
def copies(tmp_path, monkeypatch):
    bundled = tmp_path / "app" / "yt-dlp"
    bundled.parent.mkdir()
    bundled.write_bytes(b"2026.08.19")
    monkeypatch.setattr(updater, "bundled_binary", lambda name: str(bundled))
    monkeypatch.setattr(updater, "user_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(updater.offline, "is_offline", lambda: False)
    monkeypatch.setattr(updater, "_is_macos", lambda: False)
    return bundled


@pytest.fixture
def mac_copy(copies, monkeypatch):
    (copies.parent / "_internal").mkdir()
    monkeypatch.setattr(updater, "_is_macos", lambda: True)
    monkeypatch.setattr(updater, "macos_version", lambda: (13, 7))
    folder = updater.cached_dir() / "onedir-2026.09.27-first"
    folder.mkdir(parents=True)
    exe = folder / updater.ONEDIR_EXE
    exe.write_bytes(b"2026.09.27")
    updater._save_state({"onedir": {"dir": folder.name, "tag": "2026.09.27"}})
    updater.refresh_state(version_of=_version)
    assert updater.resolve_yt_dlp_path() == str(exe)
    return exe


def test_current_mac_copy_is_selected_after_probe_recovers(copies, mac_copy, monkeypatch):
    # A newer app still bundles an older downloader than the user's copy.
    copies.write_bytes(b"2026.9.1")
    updater.refresh_state_if_stale(
        version_of=lambda path: () if Path(path) == mac_copy else _version(path)
    )
    monkeypatch.setattr(updater, "_fetch_checksum", lambda *_: ("2026.09.27", "a" * 64))
    monkeypatch.setattr(updater, "_download_checked", lambda *_: pytest.fail("unexpected ZIP"))
    result = updater.update_cached_copy(version_of=_version)
    assert result.status == "current" and result.after == _version(mac_copy)
    assert _version(updater.resolve_yt_dlp_path()) == result.after


@pytest.mark.parametrize("relative", [False, True])
def test_newer_mac_path_copy_wins_when_reported_current(copies, mac_copy, monkeypatch, relative):
    copies.write_bytes(b"2026.10.30")
    monkeypatch.chdir(copies.parent.parent)
    found = copies.relative_to(copies.parent.parent) if relative else copies
    monkeypatch.setattr(updater, "bundled_binary", lambda name: name)
    monkeypatch.setattr(updater.shutil, "which", lambda name: str(found))
    monkeypatch.setattr(updater, "_fetch_checksum", lambda *_: ("2026.10.30", "a" * 64))
    monkeypatch.setattr(updater, "_download_checked", lambda *_: pytest.fail("unexpected ZIP"))
    result = updater.update_cached_copy(version_of=_version)
    assert result.status == "current" and result.after == _version(copies)
    assert updater.resolve_yt_dlp_path() == "yt-dlp"
    assert mac_copy.is_file()


def test_failed_single_file_update_keeps_last_working_copy(copies):
    cached = updater.cached_path()
    cached.parent.mkdir(parents=True)
    newer = b"2026.09.27"
    cached.write_bytes(newer)
    updater.refresh_state(version_of=_version)
    assert updater.resolve_yt_dlp_path() == str(cached)
    missed = False

    def slow_first_probe(path):
        nonlocal missed
        if Path(path) == cached and not missed:
            missed = True
            return ()
        return _version(path)

    def network_failure(*args, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: network unavailable")

    result = updater.update_cached_copy(run=network_failure, version_of=slow_first_probe)
    assert missed and result.status == "failed"
    assert cached.read_bytes() == newer
    assert updater.resolve_yt_dlp_path() == str(cached)


def test_repeated_probe_failure_does_not_replace_verified_copy(copies):
    cached = updater.cached_path()
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"2026.09.27")
    updater.refresh_state(version_of=_version)
    result = updater.update_cached_copy(
        run=lambda *a, **kw: pytest.fail("unresponsive copy cannot update"),
        version_of=lambda path: () if Path(path) == cached else _version(path),
    )
    assert result.status == "failed" and not result.completed
    assert result.message == "The copied video downloader does not start."
    assert cached.read_bytes() == b"2026.09.27"


def test_mac_failed_record_write_keeps_previous_selection(mac_copy, monkeypatch):
    new = "2026.10.30"
    real_save = updater._save_state

    def fail_record_write(state):
        if state.get("onedir", {}).get("tag") == new and "cached" in state:
            raise OSError("disk full while saving the version")
        real_save(state)

    monkeypatch.setattr(updater, "_save_state", fail_record_write)
    monkeypatch.setattr(updater, "_fetch_checksum", lambda *_: (new, "a" * 64))
    monkeypatch.setattr(updater, "_download_checked", lambda *_: None)
    monkeypatch.setattr(
        updater, "_extract_onedir",
        lambda archive, dest: (dest / updater.ONEDIR_EXE).write_bytes(new.encode("ascii")),
    )
    result = updater.update_cached_copy(version_of=_version)
    assert result.status == "failed" and "disk full" in result.message
    assert Path(updater.resolve_yt_dlp_path()) == mac_copy


@pytest.mark.parametrize("read_error", [PermissionError, FileNotFoundError])
def test_one_unreadable_state_does_not_prune_active_mac_copy(mac_copy, monkeypatch, read_error):
    real_open = open
    missed = False

    def read_once(path, *args, **kwargs):
        nonlocal missed
        if path == updater._state_path() and not missed:
            missed = True
            raise read_error("temporary read failure")
        return real_open(path, *args, **kwargs)

    later = updater.now_utc() + updater.RETIRED_GRACE * 2
    monkeypatch.setattr(updater, "now_utc", lambda: later)
    monkeypatch.setattr(updater, "open", read_once, raising=False)
    updater.refresh_state_if_stale(version_of=_version)
    assert missed
    assert mac_copy.is_file()
    assert Path(updater.resolve_yt_dlp_path()) == mac_copy


def test_failed_mac_candidate_keeps_state_from_before_probe(mac_copy, monkeypatch):
    monkeypatch.setattr(updater, "_fetch_checksum", lambda *_: ("2026.10.30", "a" * 64))
    monkeypatch.setattr(updater, "_download_checked", lambda *_: None)

    def extract(archive, dest):
        (dest / updater.ONEDIR_EXE).write_bytes(b"broken")
        # Any new best-effort read while recording the refusal would be empty.
        monkeypatch.setattr(updater, "load_state", lambda: {})

    monkeypatch.setattr(updater, "_extract_onedir", extract)
    result = updater.update_cached_copy(version_of=lambda _: ())
    assert result.status == "failed"
    state = updater._read_state()
    assert state["onedir"]["dir"] == mac_copy.parent.name
    assert "bootstrap_refused" in state


def test_startup_probe_cannot_reverse_another_mac_install(copies, mac_copy, monkeypatch):
    copies.write_bytes(b"2026.9.1")  # force the startup refresh
    new = "2026.10.30"
    monkeypatch.setattr(updater, "_fetch_checksum", lambda *_: (new, "a" * 64))
    monkeypatch.setattr(updater, "_download_checked", lambda *_: None)
    monkeypatch.setattr(
        updater, "_extract_onedir",
        lambda archive, dest: (dest / updater.ONEDIR_EXE).write_bytes(new.encode("ascii")),
    )
    published = []

    def slow_version(path):
        version = _version(path)
        if Path(path) == mac_copy and not published:
            # The second instance shares the on-disk lock and cache, but
            # has independent thread locks. Nesting models that interleaving.
            result = updater.update_cached_copy(version_of=_version)
            assert result.status == "updated"
            published.append(Path(updater.resolve_yt_dlp_path()))
            assert published[0].read_text(encoding="ascii") == new
        return version

    updater.refresh_state_if_stale(version_of=slow_version)
    assert published == [Path(updater.resolve_yt_dlp_path())]
