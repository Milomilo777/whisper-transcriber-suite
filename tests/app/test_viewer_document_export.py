"""Word and PDF from an open transcript: what the list shows, as a new file."""
from __future__ import annotations

import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("docx")
pytest.importorskip("reportlab")

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports as ve
from tests.timing import HANG_TIMEOUT


class Root:
    """``after`` runs the poll at once, a little later: no Tk needed."""

    def __init__(self):
        self.pending = []
        self.running = False

    def after(self, _ms, call):
        # A cold font scan can outlast hundreds of polls. As in Tk, each
        # callback unwinds before the next one gets a turn.
        self.pending.append(call)
        if self.running:
            return
        self.running = True
        deadline = time.monotonic() + HANG_TIMEOUT
        try:
            while self.pending:
                assert time.monotonic() < deadline
                time.sleep(0.02)
                self.pending.pop(0)()
        finally:
            self.running = False


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.master = Root()
    v.json_path = str(tmp_path / "گفتگو.json")
    v.segments = [{"start": 0.0, "end": 1.0, "text": "edited, not saved"}]
    v._comparison_media_path = v.media_path = None
    v._synced_siblings, v._sibling_plan, v._output_paths = {}, {}, None
    v._closing = False
    v._export_idle = SimpleNamespace(is_set=lambda: True)
    v._set_busy = Mock()
    monkeypatch.setattr(tv, "notify", Mock())
    monkeypatch.setattr(tv, "show_error", Mock())
    ask = Mock(side_effect=lambda **kw: str(Path(kw["initialdir"]) / kw["initialfile"]))
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", ask)
    return v


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_export_then_save_keeps_the_file_in_step(viewer, tmp_path, fmt):
    viewer._output_paths = (viewer.json_path,)
    viewer._export_document(fmt)
    path = tmp_path / f"گفتگو.{fmt}"
    assert ve.signature(fmt, path.read_bytes()) == ve.signature(fmt, ve.render_bytes(fmt, viewer.segments, "گفتگو"))
    assert viewer._output_paths[-1] == str(path)
    assert tv.notify.call_args.args[2] == "success" and viewer._set_busy.call_args.args == (False,)
    scan = ve.ScanResult(viewer._synced_siblings, viewer._sibling_plan, output_paths=viewer._output_paths)
    changed = [{"start": 0.0, "end": 1.0, "text": "a later edit"}]
    assert ve.update_exports(viewer.json_path, changed, scan).updated == [str(path)]


def test_an_exported_file_stays_in_step_after_the_window_was_closed(viewer, tmp_path, monkeypatch):
    """The next window reads History: the new file must be there, once, in History's spelling."""
    from core.history import HistoryDB

    with_slashes = lambda **kw: (Path(kw["initialdir"]) / kw["initialfile"]).as_posix()  # noqa: E731
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", with_slashes)
    db = HistoryDB(tmp_path / "history.db")
    try:
        run = db.insert_transcription(str(tmp_path / "talk.mp3"))
        db.finish_transcription(run, "finished", output_paths=[viewer.json_path])
        viewer.master.history = db
        viewer._output_paths = (viewer.json_path,)
        path = str(tmp_path / "گفتگو.docx")
        for _ in range(2):  # the person deletes the file and exports it again
            viewer._export_document("docx")
            assert db.outputs_for_transcript(viewer.json_path) == [viewer.json_path, path]
            scan = ve.ScanResult(viewer._synced_siblings, viewer._sibling_plan, output_paths=viewer._output_paths)
            changed = [{"start": 0.0, "end": 1.0, "text": "a later edit"}]
            report = ve.update_exports(viewer.json_path, changed, scan)
            assert report.updated == [path] and not report.stale
            Path(path).unlink()
        assert not db.add_transcript_output(str(tmp_path / "other.json"), path)
    finally:
        db.close()


def test_a_file_is_never_replaced(viewer, tmp_path, monkeypatch):
    old = tmp_path / "گفتگو.docx"
    old.write_bytes(b"mine")
    viewer._export_document("docx")
    assert old.read_bytes() == b"mine" and len(list(tmp_path.glob("*.docx"))) == 2
    assert viewer._sibling_plan == {}  # another name is the person's own copy
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_kw: str(old))
    viewer._export_document("docx")
    assert old.read_bytes() == b"mine" and "exists" in tv.show_error.call_args.args[2]


def test_a_failed_export_says_so_and_leaves_nothing(viewer, tmp_path, monkeypatch):
    monkeypatch.setattr(ve, "render_bytes", Mock(side_effect=RuntimeError("no font")))
    viewer._closing = True  # the window was closed meanwhile: the main window tells
    viewer._export_document("pdf")
    assert tv.show_error.call_args.args[0] is viewer.master
    assert tv.show_error.call_args.kwargs["detail"] == "no font"
    assert list(tmp_path.iterdir()) == [] and viewer._file_jobs == 0


def test_an_empty_transcript_or_a_cancelled_dialog_writes_nothing(viewer, tmp_path, monkeypatch):
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_kw: "")
    viewer._export_document("docx")
    viewer.segments = [{"text": " "}]
    viewer._export_document("docx")
    assert list(tmp_path.iterdir()) == [] and tv.notify.call_args.args[2] == "info"


class Loop:
    """``after`` keeps the call for the next turn, as the window's event loop does."""

    def __init__(self):
        self.calls = []

    def after(self, _ms, call, *args):
        self.calls.append((call, args))

    def turn(self):
        calls, self.calls = self.calls, []
        for call, args in calls:
            call(*args)


@pytest.fixture
def gate(monkeypatch):
    """Word files are built only once this is set; how often one was asked for."""
    gate, real = threading.Event(), ve.render_bytes

    def slow(*args):
        assert gate.wait(20)
        return real(*args)

    monkeypatch.setattr(ve, "render_bytes", slow)
    yield gate
    gate.set()


def _open(v):
    """The parts of an open window that Save and the exit use."""
    v.master = Loop()
    v.after = v.master.after
    v._mark_unsaved = Mock()
    v._export_lock = threading.Lock()
    v._export_idle, v._export_fast_done, v._scan_fast_done, v._scan_done = (threading.Event() for _ in range(4))
    for event in (v._export_idle, v._export_fast_done, v._scan_fast_done, v._scan_done):
        event.set()
    v._export_running, v._export_pending, v._export_poll_id = False, None, None
    v._export_reports, v._export_remaining, v._sibling_unchecked = [], set(), set()
    v._scan_start, v._confirm_legacy_exports, v._disk_stamp = None, False, None
    v._saved_segments, v._dirty = v.segments, True
    v._save_changes()
    assert tv.finish_exports_before_exit(timeout=10, pump=v.master.turn) == []
    return v


def _words(path):
    return zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")


def test_the_exit_waits_for_a_document_and_names_an_unfinished_one(viewer, tmp_path, gate):
    v = _open(viewer)
    v._export_document("docx")
    path = str(tmp_path / "گفتگو.docx")
    v._closing = True  # its window may be closed meanwhile
    working = []
    assert tv.finish_exports_before_exit(timeout=0.3, on_wait=working.append, pump=v.master.turn) == [path]
    assert working and set(working) == {1} and tv.unfinished_files() == [path]
    gate.set()
    assert tv.finish_exports_before_exit(timeout=20, pump=v.master.turn) == []
    assert "edited, not saved" in _words(path) and tv.unfinished_files() == []
    assert tv.notify.call_args.args[1] == "Saved گفتگو.docx"  # the result was still told


def test_the_exit_waits_for_a_clip_without_an_event_loop(viewer, tmp_path, monkeypatch):
    v = _open(viewer)
    v._clip_row, v._clip_progress, v._chosen_audio_track = Mock(), Mock(), lambda: None
    monkeypatch.setattr(tv.tk, "StringVar", lambda *_a: SimpleNamespace(get=lambda: "MP3"))
    done = threading.Event()

    def export(_source, path, *_a, **_kw):
        done.wait(20)
        return path

    monkeypatch.setattr(tv.clip_export, "export_clip", export)
    v._choose_clip_file("talk.mp3", 0.0, 1.0, ["mp3"])
    [path] = tv.finish_exports_before_exit(timeout=0.2)
    assert path.endswith(".mp3")
    done.set()
    assert tv.finish_exports_before_exit(timeout=20) == []
    v.master.turn()
    assert tv._FILE_JOBS == [] and v._file_jobs == 0


@pytest.mark.parametrize("closed", [False, True])
def test_a_save_during_the_export_reaches_the_new_file(viewer, tmp_path, gate, closed):
    v = _open(viewer)
    v._export_document("docx")
    v.segments, v._dirty = [{"start": 0.0, "end": 1.0, "text": "the saved words"}], True
    v._save_changes()
    v._closing = closed
    gate.set()
    assert tv.finish_exports_before_exit(timeout=20, pump=v.master.turn) == []
    path = tmp_path / "گفتگو.docx"
    assert "the saved words" in _words(path)
    assert v._synced_siblings[str(path)] == ve.file_stamp(str(path))


def test_an_unsaved_edit_during_the_export_leaves_the_file_alone(viewer, tmp_path, gate):
    v = _open(viewer)
    v._export_document("docx")
    v.segments, v._dirty = [{"start": 0.0, "end": 1.0, "text": "only typed"}], True
    gate.set()
    assert tv.finish_exports_before_exit(timeout=20, pump=v.master.turn) == []
    assert "edited, not saved" in _words(tmp_path / "گفتگو.docx")


@pytest.mark.parametrize("typed,fmt,name,starts", [
    ("ex1.pdf", "docx", "ex1.docx", b"PK"), ("ex1.DOCX", "pdf", "ex1.pdf", b"%PDF"),
    ("ex1.PDF", "pdf", "ex1.PDF", b"%PDF"), ("talk 10.30", "docx", "talk 10.30.docx", b"PK"),
    ("گفتگو.txt", "srt", "گفتگو.srt", b""), ("ex1", "pdf", "ex1.pdf", b"%PDF"),
    ("ex1. ", "docx", "ex1.docx", b"PK"), ("ex1.docx.pdf", "docx", "ex1.docx", b"PK")])
def test_a_typed_name_gets_the_ending_of_the_format(viewer, tmp_path, monkeypatch, typed, fmt, name, starts):
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_kw: str(tmp_path / typed))
    viewer._export_document(fmt)
    assert [path.name for path in tmp_path.iterdir()] == [name]
    assert (tmp_path / name).read_bytes().startswith(starts)


def test_a_corrected_name_never_replaces_a_file(viewer, tmp_path, monkeypatch):
    (tmp_path / "ex1.docx").write_bytes(b"mine")
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **_kw: str(tmp_path / "ex1.pdf"))
    viewer._export_document("docx")
    assert [path.read_bytes() for path in tmp_path.iterdir()] == [b"mine"]
    assert "exists" in tv.show_error.call_args.args[2]
    assert tv.show_error.call_args.kwargs["detail"] == "ex1.docx"  # not the name that was typed
