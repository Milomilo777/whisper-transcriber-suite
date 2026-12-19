"""Windowless viewer workflows with real JSON, scan and export workers."""
import json
import os
import threading
from pathlib import Path

import pytest

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports
from core.writers import json_writer
from tests.timing import HANG_TIMEOUT


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    cues = [
        {"start": 0, "end": 3, "language": "en", "text": "Um, welcome back."},
        {"start": 4, "end": 7, "language": "de", "text": "Er kommt um acht Uhr."},
    ]
    path.write_text(json_writer.write(cues), encoding="utf-8")
    for fmt in ("srt", "vtt"):
        path.with_suffix("." + fmt).write_bytes(viewer_exports.render_bytes(fmt, cues, ""))

    host = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    host.json_path = str(path)
    host.language = "en"
    host._closing = False
    host._find_dialog = None
    host._synced_siblings = {}
    host._sibling_plan = {}
    host._sibling_unchecked = set()
    host._scan_fast_done = threading.Event()
    host._scan_done = threading.Event()
    host._export_lock = threading.Lock()
    host._export_running = False
    host._export_idle = threading.Event()
    host._export_idle.set()
    host._export_fast_done = threading.Event()
    host._export_fast_done.set()
    host._export_reports = []
    host.after = lambda *args: None
    host._schedule_export_poll = lambda: None
    host._set_busy = lambda busy: None
    host._populate_listbox = lambda: None
    host._app_config = lambda: {}
    monkeypatch.setattr(tv, "notify", lambda *args: None)
    host._load_segments()
    host._start_scan()
    assert host._scan_done.wait(HANG_TIMEOUT)
    assert len(host._synced_siblings) == 2
    yield host
    assert host._export_idle.wait(HANG_TIMEOUT)


@pytest.mark.parametrize("name", ["viewer-export-scan", "viewer-export-update"])
def test_refused_export_thread_cannot_strand_a_save(viewer, monkeypatch, name):
    start = threading.Thread.start
    refused = []

    def refuse_once(thread):
        if thread.name == name and not refused:
            refused.append(name)
            raise RuntimeError("no threads")
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_once)
    path = Path(viewer.json_path)
    viewer._synced_siblings.clear()
    viewer._sibling_plan.clear()
    viewer._scan_siblings(path.read_text(encoding="utf-8"))
    for text in ("First correction", "Second correction"):
        viewer._apply_cue_text(0, text, "Edit cue")
        viewer._save_changes()
        assert viewer._export_idle.wait(HANG_TIMEOUT)
        assert viewer._scan_done.is_set()
        with viewer._export_lock:
            assert viewer not in tv._EXPORTING
        assert text in path.with_suffix(".srt").read_text(encoding="utf-8")
    assert refused == [name]


@pytest.mark.parametrize("suffix", [".json", ".srt"])
@pytest.mark.skipif(os.name == "nt", reason="POSIX permits replacing an open file")
def test_replacement_during_final_hash_survives(viewer, monkeypatch, suffix):
    path = Path(viewer.json_path).with_suffix(suffix)
    external = path.with_suffix(".external")
    expected = path.read_bytes().replace(b"welcome back", b"good morning")
    external.write_bytes(expected)
    digest = viewer_exports.hashlib.file_digest
    reads = []

    def swap(stream, algorithm):
        if Path(stream.name) == path:
            reads.append(1)
            if len(reads) == 2:
                os.replace(external, path)
        return digest(stream, algorithm)

    monkeypatch.setattr(viewer_exports.hashlib, "file_digest", swap)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: None)
    viewer._apply_cue_text(1, "Changed.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert len(reads) >= 2 and path.read_bytes() == expected
    if suffix == ".json":
        assert viewer._dirty
    else:
        assert viewer._export_reports[-1].raced == [str(path)]


def test_competing_saves_cannot_both_replace_the_same_revision(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from core import _checkpoint

    path = str(tmp_path / "talk.json")
    Path(path).write_bytes(b"old")
    stamp = viewer_exports.file_stamp(path)
    stamp_file = viewer_exports.file_stamp
    entered = threading.Event()
    release = threading.Event()
    contended = threading.Event()
    published = threading.Event()
    outcomes = []

    # Observe the real file lock's first retry. Starting a second thread
    # alone does not prove it got past staging while the first held the lock.
    clock = _checkpoint.time

    def retry(seconds):
        if threading.current_thread() is second:
            contended.set()
            assert published.wait(HANG_TIMEOUT)
        else:
            clock.sleep(seconds)

    def hold_after_check(name):
        result = stamp_file(name)
        if not entered.is_set():
            entered.set()
            assert release.wait(HANG_TIMEOUT)
        return result

    def save(data):
        try:
            viewer_exports.write_atomically(path, data, expect_stamp=stamp)
            outcomes.append(data)
        except viewer_exports.ChangedWhileBuilding:
            outcomes.append(None)
        finally:
            if threading.current_thread() is first:
                published.set()

    monkeypatch.setattr(viewer_exports, "file_stamp", hold_after_check)
    monkeypatch.setattr(_checkpoint, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=retry))
    first = threading.Thread(target=save, args=(b"one",))
    second = threading.Thread(target=save, args=(b"two",))
    first.start()
    try:
        assert entered.wait(HANG_TIMEOUT)
        second.start()
        assert contended.wait(HANG_TIMEOUT)
    finally:
        release.set()
        first.join(HANG_TIMEOUT)
        if second.ident is not None:
            second.join(HANG_TIMEOUT)
    assert not first.is_alive() and not second.is_alive()
    assert Path(path).read_bytes() == b"one"
    assert b"one" in outcomes and None in outcomes


@pytest.mark.parametrize("suffix", [".json", ".srt"])
def test_equal_size_and_time_do_not_authorize_overwriting_an_edit(viewer, monkeypatch, suffix):
    path = Path(viewer.json_path).with_suffix(suffix)
    before = path.stat()
    old = path.read_bytes()
    edited = old.replace(b"welcome back", b"good morning")
    assert edited != old and len(edited) == len(old)
    path.write_bytes(edited)
    # Model a coarse timestamp or a synchronization tool preserving mtime.
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: False)
    viewer._apply_cue_text(1, "Er kommt um neun Uhr.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert b"good morning" in path.read_bytes()


@pytest.mark.parametrize("suffix", [".json", ".srt"])
def test_same_stamp_edit_during_staging_is_not_replaced(viewer, monkeypatch, suffix):
    from core import _checkpoint

    path = Path(viewer.json_path).with_suffix(suffix)
    before = path.stat()
    external = path.read_bytes().replace(b"welcome back", b"good morning")
    flush = _checkpoint._flush_to_disk
    errors = []
    staged = []

    def change_during_flush(stream):
        flush(stream)
        # JSON is staged first, followed by SRT, then VTT.
        staged.append(stream.name)
        if len(staged) == (1 if suffix == ".json" else 2):
            path.write_bytes(external)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    monkeypatch.setattr(_checkpoint, "_flush_to_disk", change_during_flush)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    viewer._apply_cue_text(1, "Er kommt um neun Uhr.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert path.read_bytes() == external
    if suffix == ".json":
        assert viewer._dirty and errors
    else:
        assert viewer._export_reports[-1].raced == [str(path)]


@pytest.mark.parametrize("worker", ["viewer-export-scan", "viewer-export-update"])
def test_thread_start_failure_does_not_strand_export_updates(viewer, monkeypatch, worker):
    path = Path(viewer.json_path)
    start = threading.Thread.start
    refused = []

    def refuse_once(thread):
        if thread.name == worker and not refused:
            refused.append(worker)
            raise RuntimeError("Cannot start another thread")
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_once)
    viewer._synced_siblings.clear()
    viewer._sibling_plan.clear()
    viewer._scan_siblings(path.read_text(encoding="utf-8"))
    for text in ("First correction.", "Final correction."):
        viewer._apply_cue_text(0, text, "Edit")
        viewer._save_changes()
        assert viewer._export_idle.wait(HANG_TIMEOUT)
        assert viewer._scan_done.is_set() and viewer._export_fast_done.is_set()
        assert text in path.with_suffix(".srt").read_text(encoding="utf-8")
    with viewer._export_lock:
        assert refused == [worker] and viewer not in tv._EXPORTING


def test_remove_fillers_keeps_real_words_in_a_different_language(viewer, monkeypatch):
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)
    path = Path(viewer.json_path)
    german = viewer.segments[1]["text"]
    viewer._remove_fillers()
    viewer._undo_edit()
    assert viewer.segments[1]["text"] == german
    viewer._redo_edit()
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    saved = json.loads(path.read_bytes())
    assert saved[0]["text"] == "welcome back."
    outputs = [path.with_suffix(ext).read_text(encoding="utf-8") for ext in (".srt", ".vtt")]
    assert [saved[1]["text"], *(body.rstrip().splitlines()[-1] for body in outputs)] == [german] * 3


def test_only_recorded_exports_are_rebuilt_even_across_directories(viewer):
    path = Path(viewer.json_path)
    unrelated = path.with_suffix(".srt")
    before = unrelated.read_bytes()
    other = path.parent / "srt" / "recovered.srt"
    other.parent.mkdir()
    other.write_bytes(before)
    viewer._output_paths = (str(path), str(other))
    viewer._load_segments()
    viewer._start_scan()
    assert viewer._scan_done.wait(HANG_TIMEOUT)
    viewer._apply_cue_text(0, "Corrected.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert b"Corrected." in other.read_bytes()
    assert unrelated.read_bytes() == before


def test_listing_miss_after_scan_still_rebuilds(viewer, monkeypatch):
    monkeypatch.setattr(viewer_exports, "exports_exist", lambda path: False)
    monkeypatch.setattr(viewer_exports, "sibling_files", lambda path: [])
    viewer._apply_cue_text(0, "Corrected.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert b"Corrected." in Path(viewer.json_path).with_suffix(".srt").read_bytes()


def test_a_picker_open_requires_consent_to_adopt_unrecorded_exports(viewer, monkeypatch):
    prompts = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: prompts.append(kw) or False)
    path = Path(viewer.json_path)
    previous = path.with_suffix(".srt").read_bytes()
    viewer._confirm_legacy_exports = True
    viewer._apply_cue_text(0, "Corrected.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert prompts[0]["default"] == "no"
    assert b"Corrected." in path.read_bytes()
    assert path.with_suffix(".srt").read_bytes() == previous


def test_distinct_files_do_not_share_a_window_on_case_sensitive_volumes(tmp_path, monkeypatch):
    first, second = tmp_path / "first.json", tmp_path / "other.json"
    first.touch()
    second.touch()
    monkeypatch.setattr(tv, "path_key", lambda p: "same")
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {tv._viewer_key(str(first)): object()})
    assert tv._viewer_key(str(second)) != tv._viewer_key(str(first))
    alias = tmp_path / "alias.json"
    try:
        alias.hardlink_to(first)
    except OSError:
        pytest.skip("hard links unavailable")
    assert tv._viewer_key(str(alias)) == tv._viewer_key(str(first))


def test_history_reopens_the_exact_output_set(tmp_path):
    from core.history import HistoryDB
    outputs = [str(tmp_path / "one.json"), str(tmp_path / "two" / "one.srt")]
    with HistoryDB(tmp_path / "history.db") as history:
        row = history.insert_transcription(str(tmp_path / "one.wav"))
        assert history.finish_transcription(row, "finished", outputs)
        assert history.outputs_for_transcript(outputs[0]) == outputs
        assert history.outputs_for_transcript(str(tmp_path / "other.json")) is None


@pytest.mark.parametrize("tag", [None, "en_GB", "English"])
def test_fillers_apply_to_untagged_and_same_language_cues(viewer, monkeypatch, tag):
    viewer.language = "en-US"
    if tag is None:
        del viewer.segments[0]["language"]
    else:
        viewer.segments[0]["language"] = tag
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)
    viewer._remove_fillers()
    assert [cue["text"] for cue in viewer.segments] == ["welcome back.", "Er kommt um acht Uhr."]


def test_save_then_open_subtitle_edit_does_not_send_the_stale_srt(viewer, monkeypatch):
    path = Path(viewer.json_path)
    srt = path.with_suffix(".srt")
    external = srt.read_bytes().replace(b"welcome back", b"good morning everyone")
    srt.write_bytes(external)
    viewer._apply_cue_text(0, "Good afternoon.", "Edit cue")
    opened = []
    warnings = []
    def notice(parent, msg, kind):
        if kind == "warning":
            warnings.append(msg)

    monkeypatch.setattr(tv, "notify", notice)
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: warnings.append(a))
    monkeypatch.setattr(tv.messagebox, "showwarning", lambda *a, **kw: warnings.append(a))
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: warnings.append(a) or False)
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **kw: True)
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, config, name: opened.append(Path(name).read_bytes()))
    viewer._open_in_subtitle_edit()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert srt.read_bytes() == external
    assert b"Good afternoon." in path.read_bytes()
    assert b"Good afternoon." in path.with_suffix(".vtt").read_bytes()
    assert opened or warnings
    assert all(b"Good afternoon." in content for content in opened), opened
    assert opened == [path.with_suffix(".vtt").read_bytes()]


def test_open_waits_for_a_separate_save_and_rechecks_the_file(viewer, monkeypatch):
    path = Path(viewer.json_path)
    entered, release = threading.Event(), threading.Event()
    render = viewer_exports.render_bytes
    opened = []

    def pause(fmt, cues, audio):
        if fmt == "vtt":
            entered.set()
            assert release.wait(HANG_TIMEOUT)
        return render(fmt, cues, audio)

    wait = viewer._wait_for_subtitle_files

    def finish_save():
        release.set()
        assert wait(5)
        path.with_suffix(".srt").write_bytes(b"Another edit")
        return True

    monkeypatch.setattr(viewer_exports, "render_bytes", pause)
    monkeypatch.setattr(viewer, "_wait_for_subtitle_files", finish_save)
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, config, name: opened.append(Path(name)))
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: False)
    viewer._apply_cue_text(0, "Updated.", "Edit cue")
    viewer._save_changes()
    try:
        assert entered.wait(HANG_TIMEOUT)
        viewer._open_in_subtitle_edit()
    finally:
        release.set()
    assert opened == [path.with_suffix(".vtt")]
    assert b"Updated." in opened[0].read_bytes()


def test_failed_second_export_needs_consent_to_open_the_previous_version(viewer, monkeypatch):
    opened, prompts = [], []
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, config, name: opened.append(Path(name).read_bytes()))
    viewer._apply_cue_text(0, "First version.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)

    def fail(*args):
        raise OSError("Disk full")

    monkeypatch.setattr(viewer_exports, "render_bytes", fail)
    viewer._apply_cue_text(0, "Second version.", "Edit cue")
    viewer._save_changes()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: prompts.append(kw) or False)
    viewer._open_in_subtitle_edit()
    assert not opened and prompts[0]["default"] == "no"
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: True)
    viewer._open_in_subtitle_edit()
    assert b"First version." in opened[0]


def test_burn_and_result_card_refuse_a_pending_or_conflicted_subtitle(viewer, monkeypatch):
    path = Path(viewer.json_path)
    srt = str(path.with_suffix(".srt"))
    vtt = str(path.with_suffix(".vtt"))
    render = viewer_exports.render_bytes
    entered, release = threading.Event(), threading.Event()
    opened = []

    def pause(fmt, cues, audio):
        if fmt == "srt":
            entered.set()
            assert release.wait(HANG_TIMEOUT)
        return render(fmt, cues, audio)

    monkeypatch.setattr(viewer_exports, "render_bytes", pause)
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, cfg, name: opened.append(name))
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: False)
    viewer._apply_cue_text(0, "Corrected.", "Edit cue")
    viewer._save_changes()
    try:
        assert entered.wait(HANG_TIMEOUT)
        assert not tv.can_burn_subtitle(viewer, srt)
        tv.open_result_subtitle(viewer, {}, [srt, vtt])
        assert not opened
    finally:
        release.set()
    assert viewer._export_idle.wait(HANG_TIMEOUT)
    assert tv.can_burn_subtitle(viewer, srt)
    Path(srt).write_bytes(b"timing edits")
    assert not tv.can_burn_subtitle(viewer, srt)
    tv.open_result_subtitle(viewer, {}, [srt, vtt])
    assert opened == [vtt]


def test_closed_viewer_hands_failed_reports_to_root_once(viewer, monkeypatch):
    notices = []
    root = object()
    monkeypatch.setattr(tv, "notify", lambda *args: notices.append(args))
    viewer._export_reports.append(viewer_exports.ExportReport(failed=["missed.docx"]))
    viewer._report_after_close(root)
    viewer._report_after_close(root)
    assert len(notices) == 1
    assert notices[0][0] is root and "missed.docx" in notices[0][1]


@pytest.mark.parametrize("when", ["before", "during"])
def test_subtitle_creation_rejects_an_obsolete_json(viewer, monkeypatch, when):
    path = Path(viewer.json_path)
    path.with_suffix(".srt").unlink()
    path.with_suffix(".vtt").unlink()
    errors = []
    monkeypatch.setattr(tv, "show_error", lambda *a, **kw: errors.append(a))
    render = tv._render_sibling

    def replace(*args):
        path.write_bytes(b"[]")
        return render(*args)

    if when == "before":
        path.write_bytes(b"[]")
    else:
        monkeypatch.setattr(tv, "_render_sibling", replace)
    assert viewer._export_srt_for_subtitle_edit() is None
    assert errors
    assert not path.with_suffix(".srt").exists()
