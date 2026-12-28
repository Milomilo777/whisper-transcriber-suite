"""Unit tests for N3 batch guards: output folder writability and moved-file relocation.

Pure logic only — no Tk window, no subprocess, no network.
"""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from queue import Queue
from types import SimpleNamespace

import pytest

from app.app import App
from app.domain.task_outputs import (
    check_output_folder_writable,
    check_output_folders_writable,
    missing_input_file,
    output_folders_for_paths,
)
from app.services.transcription_service import output_formats_for, task_correlation_id, transcribe_command
from app.widgets.tabs import format_locate_confirmation, should_offer_locate
from core import _checkpoint, media_audio, task_settings
from core.task import TranscriptionTask, apply_run_options, relocate_task, task_run_options
from tests.timing import HANG_TIMEOUT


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


def test_writable_check_reports_probe_cleanup_failure(tmp_path, monkeypatch):
    def deny_delete(_path):
        raise PermissionError("Cannot delete")

    with monkeypatch.context() as patch:
        patch.setattr("app.domain.task_outputs.os.unlink", deny_delete)
        ok, detail = check_output_folder_writable(tmp_path)
    for probe in tmp_path.glob(".wts-write-check-*.tmp"):
        probe.unlink()
    assert not ok
    assert "Cannot delete" in detail


def test_destination_probe_checks_real_output_extensions(tmp_path):
    path = str(tmp_path / "episode.wav")
    template = str(tmp_path / "{ext}" / "episode.{ext}")
    assert output_folders_for_paths([path], template, formats=["srt", "json"]) == [
        str(tmp_path / "srt"), str(tmp_path / "json"),
    ]


def test_destination_uses_explicit_language_and_common_parent_for_auto(tmp_path):
    source = str(tmp_path / "episode.wav")
    parent = tmp_path / "transcripts"
    template = str(parent / "{lang}" / "episode.{ext}")
    assert output_folders_for_paths([source], template, language="fa") == [str(parent / "fa")]
    assert output_folders_for_paths([source], template, language="iw") == [str(parent / "he")]
    assert output_folders_for_paths([source], template) == [str(parent)]


def test_stamp_keeps_checked_template_and_reads_current_decode_options(monkeypatch):
    monkeypatch.setattr(task_settings, "_no_ui_from_disk",
                        lambda: {"output_filename_template": "changed.{ext}"})
    task = TranscriptionTask("recording.wav")
    task.checked_output_template = "{base}.{ext}"
    assert task_settings.stamp(task, {"vad_enabled": False})["vad_enabled"] is False
    assert task.task_settings["output_filename_template"] == "{base}.{ext}"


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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_batch_checks_inline,
) -> None:
    media_a = tmp_path / "one.mp3"
    media_b = tmp_path / "two.mp3"
    media_a.write_bytes(b"fake")
    media_b.write_bytes(b"fake")

    app = run_batch_checks_inline(App.__new__(App))
    app.app_config = {}
    app.queue = []
    app._confirm_english_only_model = lambda: True
    app._apply_task_options = lambda task: True
    app._ensure_transcribe_ready = lambda: pytest.fail("worker started before the destination passed")

    errors: list[tuple[str, str, str | None]] = []
    monkeypatch.setattr(
        "app.app.check_output_folders_writable",
        lambda folders: (False, str(tmp_path), "Permission denied"),
    )
    monkeypatch.setattr(
        "app.app.show_error",
        lambda _parent, title, msg, detail=None: errors.append((title, msg, detail)),
    )

    app._bulk_enqueue([str(media_a), str(media_b)])
    assert app.queue == []
    assert len(errors) == 1
    assert str(tmp_path) in errors[0][1]


def test_pending_batch_cannot_acquire_cloud_permission_during_collection(tmp_path):
    media = tmp_path / "private.wav"
    media.touch()
    app = App.__new__(App)
    app._closing = False
    app.app_config = {"transcribe_backend": "faster_whisper"}
    app._apply_task_options = lambda task: True
    app._prepare_batch = lambda *args: pytest.fail("local files forwarded to cloud")
    app.log = lambda text: None

    def delayed(collect, done):
        app.app_config["transcribe_backend"] = "cloud_stt"
        done(collect())

    app._run_input_check = delayed
    app._bulk_enqueue([str(media)])


def test_single_enqueue_checks_output_before_worker(tmp_path, monkeypatch, run_batch_checks_inline):
    media = tmp_path / "episode.mp3"
    media.touch()
    app = run_batch_checks_inline(App.__new__(App))
    app.fv = SimpleNamespace(get=lambda: str(media))
    app.queue = []
    app._confirm_english_only_model = lambda: True
    app._apply_task_options = lambda task: True
    app._ensure_transcribe_ready = lambda: pytest.fail("worker started before the destination passed")
    monkeypatch.setattr("app.app.check_output_folders_writable", lambda folders: (False, folders[0], "Denied"))
    errors = []
    monkeypatch.setattr("app.app.show_error", lambda p, title, body, **kw: errors.append((title, body)))

    app.add()

    assert app.queue == []
    assert errors == [("Output folder not writable", f"Cannot write to {tmp_path}. Move or copy the file to a writable folder, or check folder permissions.")]


@pytest.mark.parametrize("problem", ["restored", "original path is a folder", "no audio", "missing track"])
def test_locate_explains_why_a_file_cannot_replace_the_original(tmp_path, monkeypatch, run_batch_checks_inline, problem):
    original = TranscriptionTask(str(tmp_path / "original.wav"))
    original.status = "error"
    replacement = tmp_path / "replacement.wav"
    replacement.touch()
    app = run_batch_checks_inline(App.__new__(App))
    app.queue = [original]
    if problem == "restored":
        Path(original.file_path).touch()
    if problem == "original path is a folder":
        Path(original.file_path).mkdir()
    if problem == "missing track":
        original.audio_track = 1
    monkeypatch.setattr("app.app.filedialog.askopenfilename", lambda **kw: str(replacement))
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}] if problem == "missing track" else []})
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **kw: pytest.fail("Invalid replacement confirmed"))
    errors = []
    monkeypatch.setattr("app.app.show_error", lambda p, title, body, **kw: errors.append(body))

    app._locate_task_file(original)

    expected = {
        "restored": "The original file is available again. Retry it from the queue.",
        "original path is a folder": "Cannot read audio in original.wav.",
        "no audio": "Cannot read audio in replacement.wav.",
        "missing track": "Cannot open the selected audio track in replacement.wav.",
    }
    assert errors == [expected[problem]]
    assert app.queue == [original]


def test_locate_reports_a_duplicate_added_during_confirmation(tmp_path, monkeypatch, run_batch_checks_inline):
    original = TranscriptionTask(str(tmp_path / "original.wav"))
    original.status = "error"
    replacement = tmp_path / "already queued.wav"
    replacement.touch()
    app = run_batch_checks_inline(App.__new__(App))
    app.queue = [original]
    duplicate = TranscriptionTask(str(replacement))
    errors = []
    monkeypatch.setattr("app.app.filedialog.askopenfilename", lambda **kw: str(replacement))
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}]})
    monkeypatch.setattr("app.app.show_error", lambda p, title, body, **kw: errors.append(body))

    def confirm(*args, **kwargs):
        app.queue.append(duplicate)
        return True

    monkeypatch.setattr("app.app.messagebox.askyesno", confirm)
    app._locate_task_file(original)
    assert app.queue == [original, duplicate]
    assert errors == ["Already in the queue: already queued.wav"]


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


def test_missing_source_distinguishes_access_denied(tmp_path, monkeypatch):
    path = str(tmp_path / "file.wav")
    assert missing_input_file(path)
    Path(path).touch()
    assert not missing_input_file(path)

    def blocked(_path):
        raise PermissionError("Access denied")

    with monkeypatch.context() as patch:
        patch.setattr("app.domain.task_outputs.os.stat", blocked)
        assert not missing_input_file(path)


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
    assert output_formats_for(fresh, ["json"]) == ["srt", "txt"]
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
    assert cmd["preserve_existing_run"] is True
    resumed = TranscriptionTask(new_path)
    apply_run_options(resumed, task_run_options(fresh))
    assert resumed.preserve_existing_run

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


@pytest.mark.parametrize("problem", ["unreadable", "no track", "changed", "changed during setup"])
def test_locate_rejects_unusable_replacement(tmp_path, monkeypatch, run_batch_checks_inline, problem):
    original = TranscriptionTask(str(tmp_path / "removed USB" / "old.wav"))
    original.status = "error"
    original.audio_track = 1
    replacement = tmp_path / "مصاحبه 日本語.wav"
    replacement.write_bytes(b"audio")
    checked = []
    dialogs = []
    app = run_batch_checks_inline(App.__new__(App))
    app.queue = [original]
    monkeypatch.setattr("app.app.filedialog.askopenfilename", lambda **kwargs: str(replacement))
    monkeypatch.setattr("app.app.show_error", lambda *args, **kwargs: dialogs.append(args[2]))

    def probe(path, timeout):
        checked.append(path)
        if problem == "unreadable":
            raise subprocess.CalledProcessError(1, "ffprobe")
        return {"streams": [{}] * (1 if problem == "no track" else 2),
                "format": {"duration": "125.4"}}

    def confirm(title, text, **kwargs):
        assert problem.startswith("changed")
        assert replacement.name in text and "2:05" in text
        if problem == "changed":
            replacement.write_bytes(b"new content")
        return True

    def ready():
        assert problem == "changed during setup", "unusable input reached model setup"
        replacement.write_bytes(b"new content")
        return True

    app._ensure_transcribe_ready = ready
    monkeypatch.setattr(media_audio, "_probe", probe)
    monkeypatch.setattr("app.app.messagebox.askyesno", confirm)
    app._locate_task_file(original)
    assert checked == [str(replacement)] and len(dialogs) == 1
    assert app.queue == [original] and original.status == "error"


def test_locate_queues_fresh_task_with_the_checked_destination(tmp_path, monkeypatch, run_batch_checks_inline):
    original = TranscriptionTask(str(tmp_path / "removed USB" / "old.wav"))
    original.status = "error"
    original.audio_track = 1
    original.task_settings = {"output_filename_template": str(tmp_path / "{ext}" / "out.{ext}")}
    original.output_formats = ["srt"]
    chosen = tmp_path / "مصاحبه 日本語.wav"
    chosen.touch()
    app = run_batch_checks_inline(App.__new__(App))
    app.queue = [original]
    app.app_config = {"output_formats": ["txt"], "output_filename_template": "{base}.{ext}",
                      "auto_chapters_enabled": False}
    app._ensure_transcribe_ready = lambda: True
    app.refresh = lambda: None
    monkeypatch.setattr("app.app.filedialog.askopenfilename", lambda **kwargs: str(chosen))
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr(media_audio, "_probe",
                        lambda *args: {"streams": [{}, {}], "format": {"duration": "61"}})
    app._locate_task_file(original)
    assert len(app.queue) == 2 and app.queue[0] is original
    assert app.queue[1].file_path == str(chosen) and app.queue[1].audio_track == 1
    assert (tmp_path / "srt").is_dir()


def test_input_check_posts_from_worker_and_drops_results_after_exit():
    app = App.__new__(App)
    app._closing = False
    callbacks = Queue()
    app.post_to_main = callbacks.put
    started, release = threading.Event(), threading.Event()
    delivered = []

    def work():
        started.set()
        assert release.wait(HANG_TIMEOUT)
        return threading.get_ident()

    app._run_input_check(work, delivered.append)
    try:
        assert started.wait(HANG_TIMEOUT)
        assert callbacks.empty()
    finally:
        release.set()
    callback = callbacks.get(timeout=HANG_TIMEOUT)
    app._closing = True
    callback()
    assert delivered == []


@pytest.mark.parametrize("code", [28, 39, 112])
def test_full_destination_names_disk(tmp_path, monkeypatch, run_batch_checks_inline, code):
    media = tmp_path / "می‌خوانم.mp3"
    media.touch()
    app = run_batch_checks_inline(App.__new__(App))
    app.fv = SimpleNamespace(get=lambda: str(media))
    app.queue = []
    app._confirm_english_only_model = lambda: True
    app._apply_task_options = lambda task: True

    def refuse(path):
        error = OSError(code if code == 28 else 0, "refusal", "\\\\?\\folder")
        if code != 28:
            error.winerror = code
        raise error

    monkeypatch.setattr("app.domain.task_outputs.probe_folder_writable", refuse)
    errors = []
    monkeypatch.setattr("app.app.show_error", lambda p, title, body, **kw: errors.append(body))
    app.add()
    assert not app.queue
    assert "disk is full" in errors[0] and str(tmp_path) in errors[0] and "permissions" not in errors[0]


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_copy_lock(tmp_path):
    from _winapi import CloseHandle, CreateFile, FILE_GENERIC_READ
    from app.services.transcription_service import changed_source_text
    from core.task import TranscriptionTask

    path = tmp_path / "گفت‌وگو.wav"
    path.write_bytes(b"audio")
    task = TranscriptionTask(str(path))
    handle = CreateFile(str(path), FILE_GENERIC_READ, 0, 0, 3, 0, 0)
    try:
        assert "try again" in changed_source_text(task).lower()
    finally:
        CloseHandle(handle)
    assert "changed" in changed_source_text(task)


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_copy_lock_before_probe(tmp_path, monkeypatch):
    from _winapi import CloseHandle, CreateFile, FILE_GENERIC_READ
    from tests.app.test_file_input import _fake_app

    path = tmp_path / "录音.wav"
    path.write_bytes(b"audio")
    app = _fake_app()
    app.fv.set(str(path))
    errors = []
    monkeypatch.setattr("app.app.show_error", lambda p, title, body: errors.append(body))
    app._check_task_destinations = lambda *args: pytest.fail("locked file reached the probe")
    handle = CreateFile(str(path), FILE_GENERIC_READ, 0, 0, 3, 0, 0)
    try:
        App.add(app)
        assert "try again" in errors[0].lower()
    finally:
        CloseHandle(handle)
