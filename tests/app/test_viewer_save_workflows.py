"""Windowless viewer workflows with real JSON, scan and export workers."""
import json
import os
import threading
from pathlib import Path

import pytest

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports
from core.writers import json_writer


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
    assert host._scan_done.wait(5)
    assert len(host._synced_siblings) == 2
    yield host
    assert host._export_idle.wait(5)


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
    assert viewer._export_idle.wait(5)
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
    assert viewer._export_idle.wait(5)
    assert path.read_bytes() == external
    if suffix == ".json":
        assert viewer._dirty and errors
    else:
        assert viewer._export_reports[-1].raced == [str(path)]
