"""Window tests for private decisions. No native file dialog or real clipboard."""
import time
import threading
import tkinter as tk

import pytest

from app import rtl_shaping
from app.dialogs import private_review as ui
from app.dialogs.transcript_viewer import TranscriptViewer
from core import search


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Requires a Tk display")
    root.withdraw()
    parent = tk.Toplevel(root)
    parent.json_path = str(tmp_path / "Transcript.json")
    (tmp_path / "Transcript.json").write_bytes(b"[]")
    parent._disk_stamp = ui.viewer_exports.file_stamp(parent.json_path)
    parent.segments = [{"text": "😀文 می\u200cروم | ۱۲۳۴", "speaker": "private", "media": "file:///source.wav"},
                       {"text": "۵۶۷۸ | ١٢٣٤٥٦٧٨"}]
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda **kw: str(tmp_path))
    monkeypatch.setattr(ui, "notify", lambda *a: None)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    parent.update()
    try:
        yield parent
        assert not errors
    finally:
        root.destroy()


def settle(dlg):
    end = time.monotonic() + 10
    while dlg.winfo_exists() and dlg.busy:
        assert time.monotonic() < end
        dlg.update()
        time.sleep(.005)
    dlg.update()


def opened(viewer):
    TranscriptViewer._review_private(viewer)
    dlg = next(w for w in viewer.winfo_children() if isinstance(w, ui.PrivateReview))
    settle(dlg)
    return dlg


def test_private_flow(viewer, tmp_path, monkeypatch):
    caches = [search._folded_non_ascii, search._index, search._match_index,
              search._match_text, search._split_edges]
    before = [f.cache_info() for f in caches]
    cache = rtl_shaping._CACHE.copy()
    dlg = opened(viewer)
    assert dlg.save.instate(["disabled"]) and dlg.toggle.instate(["disabled"])
    assert len(dlg.review.pending) == 2
    dlg.hide.invoke()
    dlg.keep.invoke()
    dlg.term.insert(0, "میروم")
    dlg.search.invoke()
    settle(dlg)
    assert dlg.box.tag_ranges("match")
    dlg.hide.invoke()
    assert not int(dlg.box.cget("exportselection"))
    assert not int(dlg.term.cget("exportselection"))
    copies = []
    monkeypatch.setattr(tk.Misc, "clipboard_append", lambda *a: copies.append(a))
    if dlg.box.shaped:
        dlg.box.shaped.select(1, 2)
    else:
        dlg.box.tag_add("sel", "1.0+1c", "1.0+2c")
    dlg.box.event_generate("<<Copy>>")
    assert not copies
    dlg.mark.invoke()
    assert list(dlg.review.pending) == [(1, 2)]
    dlg.hide.invoke()
    dlg.toggle.invoke()
    settle(dlg)
    expected = "😀[…] […] | […] | ١٢٣٤٥٦٧٨"
    assert dlg.preview == expected
    assert before == [f.cache_info() for f in caches]
    assert rtl_shaping._CACHE == cache
    writes = []
    real = ui.publish

    def capture(*args):
        writes.append(threading.current_thread().daemon)
        real(*args)

    monkeypatch.setattr(ui, "publish", capture)
    dlg.save.invoke()
    settle(dlg)
    assert writes == [False]
    assert not dlg.winfo_exists()
    assert (tmp_path / "Transcript copy.txt").read_bytes() == expected.encode()
    assert (tmp_path / "Transcript.json").read_bytes() == b"[]"
    assert not ui.viewer_exports.sibling_files(viewer.json_path)


def test_revision(viewer, tmp_path):
    dlg = opened(viewer)
    dlg.hide.invoke()
    dlg.keep.invoke()
    dlg.toggle.invoke()
    settle(dlg)
    viewer.segments[0]["text"] = "changed"
    dlg.save.invoke()
    settle(dlg)
    assert not dlg.winfo_exists()
    assert not list(tmp_path.glob("*.txt"))


def test_cancel_and_reopen(viewer, tmp_path):
    dlg = opened(viewer)
    dlg.hide.invoke()
    dlg.term.insert(0, "پنهان")
    box = dlg.box
    dlg.cancel.invoke()
    assert dlg.review is dlg.preview is None
    assert not box._parts and not dlg.current() and not hasattr(dlg, "box")
    dlg = opened(viewer)
    assert not dlg.term.get() and not dlg.review.hidden and len(dlg.review.pending) == 2
    dlg.cancel.invoke()
    assert not list(tmp_path.glob("*.txt"))


def test_pages(viewer):
    viewer.segments = [{"text": "x" * 16381 + " phone@example.org " + "y" * 10000}]
    dlg = opened(viewer)
    assert dlg.box.get("match.first", "match.last") == "phone@example.org"
    dlg.hide.invoke()
    dlg.toggle.invoke()
    settle(dlg)
    assert dlg.offset == 0
    text = dlg.box.get("1.0", "end-1c")
    while not dlg.next_page.instate(["disabled"]):
        dlg.next_page.invoke()
        text += dlg.box.get("1.0", "end-1c")[512:]
    assert text == dlg.preview
    assert "phone" not in text


def test_selection_end(viewer):
    viewer.segments = [{"text": "a" * 4096 + "Z"}]
    dlg = opened(viewer)
    dlg.box.tag_add("sel", "1.0", "end")
    dlg.mark.invoke()
    dlg.hide.invoke()
    assert dlg.review.preview() == "[…]Z"


def test_long_span(viewer):
    viewer.segments = [{"text": "7" * 9000}]
    dlg = opened(viewer)
    assert not dlg.next_page.instate(["disabled"])
    dlg.next_page.invoke()
    assert dlg.box.tag_ranges("match")
    assert not dlg.prev.instate(["disabled"])


def test_busy_cancel(viewer, tmp_path, monkeypatch):
    stopped = threading.Event()

    def wait(text, term, stop):
        if stop.wait(5):
            stopped.set()
        return [(0, 1)]

    monkeypatch.setattr(ui, "scan", wait)
    dlg = opened(viewer)
    dlg.term.insert(0, "secret")
    dlg.search.invoke()
    dlg.cancel.invoke()
    assert stopped.wait(2) and dlg.review is None
    assert not list(tmp_path.glob("*.txt"))


def test_hide_all_button(viewer):
    dlg = opened(viewer)
    assert dlg.review.pending and not dlg.hide_all.instate(["disabled"])
    dlg.hide_all.invoke()
    assert not dlg.review.pending and dlg.hide_all.instate(["disabled"])
    assert dlg.toggle.instate(["!disabled"])
    dlg.destroy()
