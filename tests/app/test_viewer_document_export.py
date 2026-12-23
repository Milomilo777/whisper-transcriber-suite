"""Word and PDF from an open transcript: what the list shows, as a new file."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("docx")
pytest.importorskip("reportlab")

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports as ve


class Root:
    """``after`` runs the poll at once, a little later: no Tk needed."""

    def after(self, _ms, call):
        time.sleep(0.02)
        call()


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
