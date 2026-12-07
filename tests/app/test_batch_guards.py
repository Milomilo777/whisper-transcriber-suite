"""Unit tests for N3 batch guards: output folder writability and moved-file relocation.

Pure logic only — no Tk window, no subprocess, no network.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.app import App
from app.domain.task_outputs import (
    check_output_folder_writable,
    check_output_folders_writable,
    output_folders_for_paths,
)
from app.services.transcription_service import task_correlation_id, transcribe_command
from app.widgets.tabs import format_locate_confirmation, should_offer_locate
from core import _checkpoint
from core.task import TranscriptionTask, relocate_task


# --- Output folder writability ----------------------------------------------


def test_writable_normal_folder(tmp_path: Path) -> None:
    ok, detail = check_output_folder_writable(tmp_path)
    assert ok is True
    assert detail == ""
    assert list(tmp_path.glob(".wts-write-check-*.tmp")) == []


def test_writable_missing_folder_is_created(tmp_path: Path) -> None:
    target = tmp_path / "missing_parent" / "output_dir"
    assert not target.exists()
    ok, detail = check_output_folder_writable(target)
    assert ok is True
    assert detail == ""
    assert target.is_dir()
    assert list(target.glob(".wts-write-check-*.tmp")) == []


def test_writable_missing_folder_blocked_by_file(tmp_path: Path) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    ok, detail = check_output_folder_writable(blocker / "child")
    assert ok is False
    assert detail


def test_writable_empty_and_nul_paths() -> None:
    for bad in ("", "   ", "bad\x00path"):
        ok, detail = check_output_folder_writable(bad)
        assert ok is False
        assert detail


def test_writable_read_only_folder(tmp_path: Path) -> None:
    ro = tmp_path / "readonly"
    ro.mkdir()
    ro.chmod(0o555)
    try:
        # Some environments (root on POSIX, Windows ACLs) ignore 0o555 on dirs.
        probe = ro / ".os-allows-write"
        try:
            probe.write_bytes(b"x")
        except OSError:
            pass
        else:
            probe.unlink(missing_ok=True)
            pytest.skip("OS/user permissions allow writing to a 0o555 directory")

        ok, detail = check_output_folder_writable(ro)
        assert ok is False
        assert detail
    finally:
        ro.chmod(0o755)


def test_writable_path_with_spaces_and_non_ascii(tmp_path: Path) -> None:
    folder = tmp_path / "my batch فارسی 日本語"
    ok, detail = check_output_folder_writable(folder)
    assert ok is True
    assert detail == ""
    assert folder.is_dir()
    assert list(folder.glob(".wts-write-check-*.tmp")) == []


def test_check_output_folders_writable_stops_on_first_failure(tmp_path: Path) -> None:
    good = tmp_path / "good"
    good.mkdir()
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    bad = blocker / "sub"

    ok, failing, detail = check_output_folders_writable([good, good, bad])
    assert ok is False
    assert failing == str(bad)
    assert detail


def test_output_folders_for_paths_dedup_and_traversal_guard(tmp_path: Path) -> None:
    a = str(tmp_path / "a.mp3")
    b = str(tmp_path / "b.mp3")
    assert output_folders_for_paths([a, b]) == [str(tmp_path)]

    # Path traversal in template must fall back to the source file's own folder.
    assert output_folders_for_paths([a], template="../escape/{base}.{ext}") == [str(tmp_path)]


def test_bulk_enqueue_blocks_when_output_folder_unwritable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    media_a = tmp_path / "one.mp3"
    media_b = tmp_path / "two.mp3"
    media_a.write_bytes(b"fake")
    media_b.write_bytes(b"fake")

    app = App.__new__(App)
    app.app_config = {}
    app.queue = []
    logs: list[str] = []
    monkeypatch.setattr(app, "log", logs.append)

    errors: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(
        "app.app.check_output_folders_writable",
        lambda folders: (False, str(tmp_path), "Permission denied"),
    )
    monkeypatch.setattr(
        "app.app.show_error",
        lambda _parent, title, msg, detail=None: errors.append((title, msg, detail)),
    )

    count = app._bulk_enqueue([str(media_a), str(media_b)])
    assert count == 0
    assert app.queue == []
    assert len(errors) == 1
    assert str(tmp_path) in errors[0][1]
    assert any(str(tmp_path) in line for line in logs)


# --- Locate file & relocate_task --------------------------------------------


@pytest.mark.parametrize(
    ("status", "exists", "expected"),
    [
        ("error", False, True),
        ("error", True, False),
        ("waiting", False, False),
        ("running", False, False),
        ("paused", False, False),
        ("finished", False, False),
        ("cancelled", False, False),
    ],
)
def test_should_offer_locate(status: str, exists: bool, expected: bool) -> None:
    assert should_offer_locate(status, exists) is expected


def test_format_locate_confirmation_known_and_unknown_duration() -> None:
    known = format_locate_confirmation(os.path.join("D:\\usb", "interview.mp4"), 125.4)
    assert "interview.mp4" in known
    assert "2:05" in known

    for bad_dur in (None, 0.0, -3.0, float("nan"), float("inf")):
        unknown = format_locate_confirmation(os.path.join("D:\\usb", "clip.wav"), bad_dur)
        assert "clip.wav" in unknown
        assert "2:05" not in unknown

    multilingual = format_locate_confirmation(
        os.path.join("C:\\media", "مصاحبه فارسی 日本語 clip.mp4"), 61.0,
    )
    assert "مصاحبه فارسی 日本語 clip.mp4" in multilingual
    assert "1:01" in multilingual


def test_relocate_task_fresh_identity_same_settings_no_checkpoint_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_checkpoint, "user_data_dir", lambda: tmp_path / "data")
    old_path = str(tmp_path / "usb_gone" / "episode.mp4")
    new_path = str(tmp_path / "local copy" / "episode.mp4")

    old = TranscriptionTask(old_path)
    old.status = "error"
    old.error_reason = "File not found"
    old.language = "fa"
    old.languages = ("fa", "en")
    old.clip_start = 12.5
    old.clip_end = 95.0
    old.whisper_task = "translate"
    old.audio_track = 1
    old.output_formats = ["srt", "txt"]
    old.task_settings = {"vad_enabled": False, "hotwords": "alpha"}
    old.history_id = 77
    old.task_id = "h77"
    old.resume = True
    old.resume_checkpoint_id = "a" * 32
    old.resume_from_checkpoint = "b" * 32
    old.repair_name = "repaired-audio-1-abcdefgh.wav"
    old.output_paths = ["/old/episode.srt"]

    fresh = relocate_task(old, new_path)

    assert fresh is not old
    assert fresh.file_path == new_path
    assert fresh.status == "waiting"
    # Settings preserved (and detached from old task).
    assert fresh.language == "fa"
    assert fresh.languages == ("fa", "en")
    assert fresh.clip_start == 12.5
    assert fresh.clip_end == 95.0
    assert fresh.whisper_task == "translate"
    assert fresh.audio_track == 1
    assert fresh.output_formats == ["srt", "txt"]
    assert fresh.task_settings == {"vad_enabled": False, "hotwords": "alpha"}
    fresh.output_formats.append("json")
    assert fresh.task_settings is not None
    fresh.task_settings["vad_enabled"] = True
    assert old.output_formats == ["srt", "txt"]
    assert old.task_settings == {"vad_enabled": False, "hotwords": "alpha"}

    # Fresh identity and no checkpoint reuse.
    assert fresh.history_id == 0
    assert fresh.task_id == ""
    assert fresh.run_id != old.run_id
    assert task_correlation_id(fresh) != task_correlation_id(old)
    assert fresh.resume is False
    assert fresh.resume_checkpoint_id == ""
    assert fresh.resume_from_checkpoint == ""
    assert fresh.repair_name is None
    assert _checkpoint.checkpoint_path(fresh.file_path) != _checkpoint.checkpoint_path(old.file_path)

    cmd = transcribe_command(fresh)
    assert cmd["file_path"] == new_path
    assert cmd["resume"] is False
    assert "resume_from_checkpoint" not in cmd

    # Old failed entry is completely unchanged.
    assert old.file_path == old_path
    assert old.status == "error"
    assert old.error_reason == "File not found"
    assert old.history_id == 77
    assert old.task_id == "h77"
    assert old.resume is True
    assert old.resume_checkpoint_id == "a" * 32
    assert old.resume_from_checkpoint == "b" * 32
    assert old.repair_name == "repaired-audio-1-abcdefgh.wav"
    assert old.output_paths == ["/old/episode.srt"]


def test_relocate_task_rejects_empty_path() -> None:
    old = TranscriptionTask("C:\\missing\\clip.mp4")
    for bad in ("", "   "):
        with pytest.raises(ValueError):
            relocate_task(old, bad)
