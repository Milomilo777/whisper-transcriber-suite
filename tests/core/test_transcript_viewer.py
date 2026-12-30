"""Headless smoke for the in-app transcript viewer.

Drives the real ``app.dialogs.transcript_viewer.TranscriptViewer``
class against a JSON fixture so the widget tree is constructed,
the segments are populated, search filters the list, and segment
selection invokes the seek hook. No VLC dependency — VLC is
treated as optional and the viewer falls back gracefully when
libvlc isn't present, which is the CI scenario.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

from tests.timing import HANG_TIMEOUT

tk = pytest.importorskip("tkinter")
from tests.app.tk_pump import pump as _update


SAMPLE_SEGMENTS = [
    {"start": 0.0, "end": 1.5, "text": "Hello world", "speaker": "Speaker 00"},
    {"start": 1.5, "end": 3.0, "text": "Second segment", "speaker": "Speaker 01"},
    {"start": 3.0, "end": 5.0, "text": "Third with no speaker"},
]


@pytest.fixture
def sample_json(tmp_path):
    json_path = tmp_path / "demo.json"
    json_path.write_text(json.dumps(SAMPLE_SEGMENTS, ensure_ascii=False), encoding="utf-8")
    return str(json_path)


def test_viewer_loads_segments_into_tree(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            children = viewer.tree.get_children()
            assert len(children) == 3
            # Time column on the first row should be "00:00:00".
            assert viewer.tree.item(children[0], "values")[0] == "00:00:00"
            # Speaker column carries the diarisation label when present
            assert viewer.tree.item(children[0], "values")[1] == "Speaker 00"
            assert viewer.tree.item(children[2], "values")[1] == ""
        finally:
            viewer._on_close()
    finally:
        root.destroy()


@pytest.mark.parametrize("query", ["hello", "second"])
def test_open_at_result_reveals_the_cue_in_reading_view(sample_json, query):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            viewer.search_var.set(query)
            viewer._reading_enabled.set(True)
            viewer._toggle_reading()
            viewer._select_segment_near(1.5, 1)
            assert not viewer._reading_enabled.get()
            assert viewer.tree.selection() == ("1",)
            assert viewer.search_var.get() == ("" if query == "hello" else query)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_a_transcript_opens_as_running_text_and_the_persons_choice_is_kept(sample_json, monkeypatch):
    """The table cut long lines off; the readable text was behind a small tick at the bottom."""
    from app.dialogs import transcript_viewer as tv

    saved = []
    monkeypatch.setattr(tv, "save_config", lambda config: saved.append(dict(config)))
    root = tk.Tk()
    root.withdraw()
    root.app_config = {}  # type: ignore[attr-defined]
    try:
        viewer = tv.TranscriptViewer(root, sample_json)
        assert viewer._reading_enabled.get() and viewer._reading_text.winfo_manager() == "grid"
        assert "hello" in viewer._reading_text.get("1.0", "end").lower() and not viewer.tree.winfo_manager()
        viewer.search_var.set("hello")  # a match is a line: the list comes, the choice stays
        assert not viewer._reading_enabled.get() and viewer.tree.winfo_manager() == "grid"
        assert viewer.filtered_indices and saved == []
        viewer._on_close()

        viewer = tv.TranscriptViewer(root, sample_json)
        assert viewer._reading_enabled.get()
        tick = next(w for bar in viewer._reading_text.master.winfo_children() for w in bar.winfo_children()
                    if w.winfo_class() == "TCheckbutton" and w.cget("text") == "Reading view")
        tick.invoke()
        assert saved == [{"viewer_reading_view": False}]
        viewer._on_close()

        viewer = tv.TranscriptViewer(root, sample_json)
        assert not viewer._reading_enabled.get() and viewer.tree.winfo_manager() == "grid"
        viewer._on_close()

        root.app_config["viewer_reading_view"] = True  # type: ignore[attr-defined]
        viewer = tv.TranscriptViewer(root, sample_json, initial_seek_seconds=1.5, initial_segment_index=1)
        assert not viewer._reading_enabled.get() and viewer.tree.selection() == ("1",)  # a search result
        viewer._on_close()
    finally:
        root.destroy()


def test_viewer_search_filters_the_tree(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            viewer.search_var.set("second")
            viewer.update_idletasks()
            children = viewer.tree.get_children()
            assert len(children) == 1
            assert "Second segment" in viewer.tree.item(children[0], "values")[2]
            # Clearing the filter brings them all back.
            viewer.search_var.set("")
            viewer.update_idletasks()
            assert len(viewer.tree.get_children()) == 3
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_handles_missing_media_gracefully(sample_json):
    """The JSON lives in a tmp path with no media next to it. The
    viewer must still build cleanly; the embedded player either
    runs in a degraded "no media" state or is disabled by the
    VLC-fallback path."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert viewer.media_path is None
            # The play button is either disabled (when VLC absent) or
            # exists. Either way, the widget must exist and be usable.
            assert viewer.play_btn is not None
        finally:
            viewer._on_close()
    finally:
        root.destroy()


@pytest.mark.parametrize("mapped", [False, True], ids=["requested", "desktop"])
def test_viewer_clock_fits_when_skip_buttons_fill_the_media_pane(sample_json, monkeypatch, mapped):
    from tkinter import ttk

    from app.dialogs import transcript_viewer as tv

    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    root = tk.Tk()
    root.withdraw()
    try:
        viewer = tv.TranscriptViewer(root, sample_json)
        try:
            viewer.time_var.set("100:00:00 / 120:00:00")
            viewer.update_idletasks()
            clock = next(
                label for frame in viewer._transport.winfo_children()
                for label in frame.winfo_children()
                if isinstance(label, ttk.Label) and str(label["textvariable"]) == str(viewer.time_var)
            )
            # Leave room for all four skips, but little space beside them.
            skips_width = sum(b.winfo_reqwidth() + 4 for b in viewer._skip_btns)
            assert clock.winfo_reqwidth() > 12
            target = skips_width + 12
            transport = viewer._transport
            assert transport.winfo_reqwidth() <= target

            if not mapped:
                return
            root.deiconify()
            viewer.deiconify()
            viewer.update()
            if not viewer.winfo_ismapped():
                pytest.skip("requires a mapped desktop")
            viewer._right_notebook.select(transport.master)
            viewer.update_idletasks()
            panes = viewer.tree.master.master
            panes.sashpos(0, panes.sashpos(0) + transport.winfo_width() - target)
            viewer.update_idletasks()
            assert transport.winfo_width() == target
            assert clock.winfo_ismapped()
            assert clock.winfo_width() >= clock.winfo_reqwidth()
            assert viewer.seek_scale.winfo_width() > 1
            assert all(b.winfo_width() >= b.winfo_reqwidth() for b in viewer._skip_btns)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_invalid_json_shows_empty_list(tmp_path, monkeypatch):
    """If the JSON is invalid, the viewer must not crash on
    construction — it logs the error via a messagebox and shows
    an empty tree."""
    from app.dialogs import transcript_viewer

    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json", encoding="utf-8")

    # Stub out the error messagebox so the test isn't blocked by a
    # modal popup during CI.
    monkeypatch.setattr(transcript_viewer.messagebox, "showerror", lambda *a, **kw: None)

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = transcript_viewer.TranscriptViewer(root, str(bad))
        viewer.withdraw()
        try:
            assert viewer.tree.get_children() == ()
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_dict_root_explains_wrong_file(tmp_path, monkeypatch):
    """A dict-root JSON (e.g. a credentials/config file) must not crash;
    it shows an empty list and surfaces a 'pick the .json' style error
    rather than a raw 'root must be a list' message."""
    from app.dialogs import transcript_viewer

    cfg = tmp_path / "creds.json"
    cfg.write_text(json.dumps({"token": "secret"}), encoding="utf-8")

    captured: dict[str, str] = {}

    def _fake_showerror(title, message, **kw):
        captured["title"] = title
        captured["message"] = message

    monkeypatch.setattr(transcript_viewer.messagebox, "showerror", _fake_showerror)

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = transcript_viewer.TranscriptViewer(root, str(cfg))
        viewer.withdraw()
        try:
            assert viewer.tree.get_children() == ()
            assert "not a transcript" in captured.get("message", "")
        finally:
            viewer._on_close()
    finally:
        root.destroy()


# --- v0.7.0 enhancements (B1) ------------------------------------------------


def test_strip_fillers_removes_uh_um_er():
    from app.dialogs.transcript_viewer import _strip_fillers, _filler_regex

    pat = _filler_regex()
    assert _strip_fillers("uh hello there", pat) == "hello there"
    assert _strip_fillers("Hello, um, world", pat) == "Hello, world"
    # Doesn't strip a legitimate trailing 'er' as in 'eraser':
    assert "eraser" in _strip_fillers("the eraser", pat)


def test_segment_min_probability_helpers():
    from app.dialogs.transcript_viewer import _segment_min_probability

    seg_with = {"words": [{"probability": 0.9}, {"probability": 0.7}]}
    assert _segment_min_probability(seg_with) == 0.7
    seg_without: dict = {}
    assert _segment_min_probability(seg_without) is None


def test_viewer_rename_speaker_globally(tmp_path):
    """Right-click → Rename speaker rewrites every segment with the
    same label and flags the viewer dirty."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "a", "speaker": "Speaker 00"},
        {"start": 1.0, "end": 2.0, "text": "b", "speaker": "Speaker 01"},
        {"start": 2.0, "end": 3.0, "text": "c", "speaker": "Speaker 00"},
    ]
    p = tmp_path / "rn.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            # simpledialog blocks on a modal — stub the input.
            tv_mod.ask_text = lambda *a, **kw: "Alice"  # type: ignore[attr-defined]
            tv_mod.messagebox.showinfo = lambda *a, **kw: None  # type: ignore[attr-defined]
            viewer._rename_speaker("Speaker 00")
            assert viewer.segments[0]["speaker"] == "Alice"
            assert viewer.segments[1]["speaker"] == "Speaker 01"
            assert viewer.segments[2]["speaker"] == "Alice"
            assert viewer._dirty is True
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_remove_fillers_button(tmp_path):
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "uh hello there"},
        {"start": 1.0, "end": 2.0, "text": "world, um, hi"},
    ]
    p = tmp_path / "fil.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p), language="en")
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.askyesno = lambda *a, **kw: True  # type: ignore[attr-defined]
            tv_mod.messagebox.showinfo = lambda *a, **kw: None  # type: ignore[attr-defined]
            viewer._remove_fillers()
            assert "uh" not in viewer.segments[0]["text"].lower().split()
            assert "um" not in viewer.segments[1]["text"].lower().split(", ")
            assert viewer._dirty is True
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_save_changes_round_trips(tmp_path):
    """Editing a segment then Save Changes must write the new
    segments back through the writer."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [{"start": 0.0, "end": 1.0, "text": "hello"}]
    p = tmp_path / "rt.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.showinfo = lambda *a, **kw: None  # type: ignore[attr-defined]
            viewer.segments[0]["text"] = "goodbye"
            viewer._dirty = True
            viewer._save_changes()
            payload = json.loads(p.read_text(encoding="utf-8"))
            assert payload[0]["text"] == "goodbye"
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_confidence_tags_applied(tmp_path):
    """Segments with low word confidence get the conf_low tag; high
    confidence gets conf_high."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "low",
         "words": [{"start": 0.0, "end": 1.0, "word": "low", "probability": 0.3}]},
        {"start": 1.0, "end": 2.0, "text": "high",
         "words": [{"start": 1.0, "end": 2.0, "word": "high", "probability": 0.95}]},
        {"start": 2.0, "end": 3.0, "text": "med",
         "words": [{"start": 2.0, "end": 3.0, "word": "med", "probability": 0.7}]},
    ]
    p = tmp_path / "conf.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            children = viewer.tree.get_children()
            assert "conf_low" in viewer.tree.item(children[0], "tags")
            assert "conf_high" in viewer.tree.item(children[1], "tags")
            assert "conf_med" in viewer.tree.item(children[2], "tags")
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_find_replace_replace_all(tmp_path):
    """FindReplaceDialog.replace_all rewrites every match in memory
    and flags the viewer dirty."""
    from app.dialogs.transcript_viewer import TranscriptViewer, FindReplaceDialog

    segs = [
        {"start": 0.0, "end": 1.0, "text": "color of the sky"},
        {"start": 1.0, "end": 2.0, "text": "another color word"},
        {"start": 2.0, "end": 3.0, "text": "different topic"},
    ]
    p = tmp_path / "fr.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.showinfo = lambda *a, **kw: None  # type: ignore[attr-defined]
            dlg = FindReplaceDialog(viewer)
            dlg.find_var.set("color")
            dlg.replace_var.set("colour")
            dlg.replace_all()
            assert viewer.segments[0]["text"] == "colour of the sky"
            assert viewer.segments[1]["text"] == "another colour word"
            assert viewer.segments[2]["text"] == "different topic"
            assert viewer._dirty is True
            dlg.destroy()
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def _worded(start: float, text: str) -> dict:
    return {"start": start, "end": start + 1.0, "text": text,
            "words": [{"start": start + 0.1 * i, "end": start + 0.1 * i + 0.1,
                       "word": w, "probability": 0.9}
                      for i, w in enumerate(text.split())]}


def test_set_segment_text_drops_only_stale_words():
    from app.dialogs.transcript_viewer import _set_segment_text

    seg = _worded(0.0, "color of the sky")
    _set_segment_text(seg, "colour of the sky")
    assert seg["text"] == "colour of the sky" and "words" not in seg
    seg = _worded(0.0, "color of the sky")
    _set_segment_text(seg, "color  of the sky")  # spacing only
    assert len(seg["words"]) == 4
    plain = {"start": 0.0, "end": 1.0, "text": "a"}
    _set_segment_text(plain, "b")
    assert plain == {"start": 0.0, "end": 1.0, "text": "b"}


def test_edits_in_the_viewer_drop_stale_words(tmp_path, monkeypatch):
    """Replace and filler removal change only ``text``; the old per-word
    list must go with it, or VTT/ASS exports bring the old words back."""
    from app.dialogs import transcript_viewer as tv_mod
    from app.dialogs.transcript_viewer import FindReplaceDialog, TranscriptViewer
    from core.writers import vtt

    segs = [_worded(0.0, "color of the sky"), _worded(1.0, "uh hello there"),
            _worded(2.0, "different topic")]
    p = tmp_path / "words.json"
    p.write_text(json.dumps(segs), encoding="utf-8")
    monkeypatch.setattr(tv_mod.messagebox, "showinfo", lambda *a, **kw: None)
    monkeypatch.setattr(tv_mod.messagebox, "askyesno", lambda *a, **kw: True)

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p), language="en")
        viewer.withdraw()
        try:
            dlg = FindReplaceDialog(viewer)
            dlg.find_var.set("color")
            dlg.replace_var.set("colour")
            dlg.replace_all()
            dlg.destroy()
            viewer._remove_fillers()
            assert "words" not in viewer.segments[0]
            assert "words" not in viewer.segments[1]
            assert len(viewer.segments[2]["words"]) == 2
            out = vtt.write(viewer.segments)
            assert "colour of the sky" in out and "<c>color</c>" not in out
            assert "<c>uh</c>" not in out and "<c>different</c>" in out
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_find_replace_backreference_in_replacement_is_literal():
    """Replacement strings that look like regex backreferences
    (e.g. ``\\1``, ``\\g<0>``) must be inserted LITERALLY, not
    interpreted as regex syntax — otherwise the user gets a
    misleading crash or silent garbage in the transcript."""
    from app.dialogs.transcript_viewer import FindReplaceDialog

    out = FindReplaceDialog._safe_replace("Hello world", "world", r"\1", False)
    assert out == r"Hello \1"

    out = FindReplaceDialog._safe_replace("Hello world", "world", r"\g<name>", False)
    assert out == r"Hello \g<name>"

    out = FindReplaceDialog._safe_replace("Hello world", "world", r"\\", False)
    assert out == r"Hello \\"


def test_find_replace_rejects_whitespace_only_needle(tmp_path):
    """Find with whitespace-only needle must noop instead of
    destructively replacing every space in every segment."""
    from app.dialogs.transcript_viewer import TranscriptViewer, FindReplaceDialog

    segs = [{"start": 0.0, "end": 1.0, "text": "hello world"}]
    p = tmp_path / "ws.json"
    p.write_text(json.dumps(segs), encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.showinfo = lambda *a, **kw: None  # type: ignore[attr-defined]
            dlg = FindReplaceDialog(viewer)
            dlg.find_var.set("  ")
            dlg.replace_var.set("X")
            dlg.replace_all()
            assert viewer.segments[0]["text"] == "hello world"
            assert viewer._dirty is False
            dlg.destroy()
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_speaker_rename_rejects_empty_input(tmp_path):
    """Renaming a speaker to empty / whitespace-only must noop,
    otherwise every matching label gets silently erased."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "a", "speaker": "Speaker 00"},
    ]
    p = tmp_path / "rn2.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            from app.dialogs import transcript_viewer as tv_mod
            # ask_text returns " " (whitespace) — viewer must noop.
            tv_mod.ask_text = lambda *a, **kw: "   "  # type: ignore[attr-defined]
            viewer._rename_speaker("Speaker 00")
            assert viewer.segments[0]["speaker"] == "Speaker 00"
            assert viewer._dirty is False
        finally:
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_suspect_segments_get_red_background(tmp_path):
    """A segment carrying ``suspect=True`` must be rendered with the
    ``suspect`` row tag so the viewer highlights it in red. Tag layers
    UNDER the karaoke ``active`` tag and OVER the confidence colour."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    segs = [
        {"start": 0.0, "end": 1.0, "text": "real speech"},
        {
            "start": 1.0, "end": 2.0,
            "text": "Thanks for watching!",
            "suspect": True,
            "suspect_reason": "bag-of-hallucinations",
        },
        {
            "start": 2.0, "end": 3.0,
            "text": "low confidence and suspect",
            "suspect": True,
            "suspect_reason": "repetition",
            "words": [
                {"start": 2.0, "end": 3.0, "word": "x", "probability": 0.2}
            ],
        },
    ]
    p = tmp_path / "sus.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            children = viewer.tree.get_children()
            tags0 = viewer.tree.item(children[0], "tags")
            tags1 = viewer.tree.item(children[1], "tags")
            tags2 = viewer.tree.item(children[2], "tags")
            assert "suspect" not in tags0
            assert "suspect" in tags1
            # Suspect + low confidence must coexist.
            assert "suspect" in tags2
            assert "conf_low" in tags2
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_strip_fillers_collapses_space_before_punctuation():
    """When an inline filler is removed, any space-before-punctuation
    artefact left behind must be tidied. The terminal-punctuation
    case ("Hello um!") collapses the filler word AND its trailing
    "!" because the regex treats them as one unit — this is the
    documented behaviour. The interesting case is the inline one."""
    from app.dialogs.transcript_viewer import _strip_fillers, _filler_regex

    pat = _filler_regex()
    # Inline filler — punctuation that wasn't part of the filler
    # group survives the cleanup.
    assert _strip_fillers("Are you um sure?", pat) == "Are you sure?"


# --- transport-bar pure helpers (seek slider / skip / MM:SS) ----------------
# These are pure functions — no Tk, no VLC — so they run on every platform
# regardless of whether libvlc or a display is present.


# --- manual timestamp editing (Edit timestamp... right-click menu) --------


def test_fmt_hms_ms_and_parse_round_trip():
    from app.dialogs.transcript_viewer import _fmt_hms_ms, _parse_hms_ms

    assert _fmt_hms_ms(0.0) == "00:00:00.000"
    assert _fmt_hms_ms(3661.5) == "01:01:01.500"
    assert _parse_hms_ms("01:01:01.500") == pytest.approx(3661.5)
    # MM:SS.mmm (no hour component) also parses.
    assert _parse_hms_ms("01:01.500") == pytest.approx(61.5)
    # Bare seconds.
    assert _parse_hms_ms("83.25") == pytest.approx(83.25)


def test_parse_hms_ms_rejects_garbage():
    from app.dialogs.transcript_viewer import _parse_hms_ms

    assert _parse_hms_ms("") is None
    assert _parse_hms_ms("   ") is None
    assert _parse_hms_ms("not a time") is None
    assert _parse_hms_ms("-5") is None
    assert _parse_hms_ms("1:2:3:4") is None
    assert _parse_hms_ms("-1:00:00") is None
    # Non-finite floats parse as valid Python floats but are not usable
    # timestamps — int(inf) crashes _fmt_hms later, so reject at the door.
    assert _parse_hms_ms("inf") is None
    assert _parse_hms_ms("Infinity") is None
    assert _parse_hms_ms("1e400") is None
    assert _parse_hms_ms("nan") is None
    assert _parse_hms_ms("1:00:inf") is None


def test_edit_timestamp_rejects_infinite_value(tmp_path):
    """Typing "inf" / "1e400" into the timestamp editor must be refused
    with the inline error, leaving the segment untouched — storing inf
    used to crash the list rebuild (OverflowError in _fmt_hms)."""
    from app.dialogs.transcript_viewer import TranscriptViewer, EditTimestampDialog

    segs = [{"start": 1.0, "end": 2.0, "text": "a"}]
    p = tmp_path / "ets_inf.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            dlg = EditTimestampDialog(viewer, 0)
            dlg.start_var.set("inf")
            dlg.end_var.set("00:00:03.000")
            dlg._save()
            assert viewer.segments[0]["start"] == 1.0
            assert viewer._dirty is False
            assert "valid time" in dlg.error_var.get()
        finally:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_loads_non_finite_timestamps_without_crashing(tmp_path):
    """A transcript JSON containing the bare ``NaN`` / ``Infinity``
    literals (Python's json writes and parses those by default) must
    load as a normal viewer with the bad timestamps shown as 00:00:00,
    not crash construction with ValueError/OverflowError."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    p = tmp_path / "nonfinite.json"
    p.write_text(
        json.dumps(
            [
                {"start": float("nan"), "end": 1.0, "text": "nan start"},
                {"start": 0.0, "end": float("inf"), "text": "inf end"},
            ]
        ),
        encoding="utf-8",
    )

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            children = viewer.tree.get_children()
            assert len(children) == 2
            assert viewer.tree.item(children[0], "values")[0] == "00:00:00"
            assert viewer.tree.item(children[1], "values")[0] == "00:00:00"
            assert viewer.tree.item(children[0], "values")[2] == "nan start"
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_segment_has_timing_issue_flags_overlap_and_short_duration():
    from app.dialogs.transcript_viewer import _segment_has_timing_issue

    segs = [
        {"start": 0.0, "end": 2.0},
        {"start": 1.0, "end": 3.0},   # overlaps segment 0's end (2.0)
        {"start": 3.0, "end": 3.5},   # under 1s duration
        {"start": 4.0, "end": 6.0},   # clean
    ]
    assert _segment_has_timing_issue(segs, 0) is False
    assert _segment_has_timing_issue(segs, 1) is True
    assert _segment_has_timing_issue(segs, 2) is True
    assert _segment_has_timing_issue(segs, 3) is False
    # Out-of-range indices are just False, never raise.
    assert _segment_has_timing_issue(segs, -1) is False
    assert _segment_has_timing_issue(segs, 99) is False


def test_viewer_edit_timestamp_updates_only_that_segment(tmp_path):
    """EditTimestampDialog._save must rewrite only the targeted
    segment's start/end and flag the viewer dirty — neighbouring
    segments must not shift."""
    from app.dialogs.transcript_viewer import TranscriptViewer, EditTimestampDialog

    segs = [
        {"start": 0.0, "end": 1.0, "text": "a"},
        {"start": 1.0, "end": 2.0, "text": "b"},
        {"start": 2.0, "end": 3.0, "text": "c"},
    ]
    p = tmp_path / "ets.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            dlg = EditTimestampDialog(viewer, 1)
            dlg.start_var.set("00:00:05.000")
            dlg.end_var.set("00:00:06.500")
            dlg._save()
            assert viewer.segments[1]["start"] == pytest.approx(5.0)
            assert viewer.segments[1]["end"] == pytest.approx(6.5)
            # Neighbours untouched.
            assert viewer.segments[0]["start"] == 0.0
            assert viewer.segments[0]["end"] == 1.0
            assert viewer.segments[2]["start"] == 2.0
            assert viewer.segments[2]["end"] == 3.0
            assert viewer._dirty is True
        finally:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_edit_timestamp_rejects_end_before_start(tmp_path):
    """An invalid edit (end <= start) must show an inline error and
    leave the segment's timestamps untouched — no crash, no silent
    corruption."""
    from app.dialogs.transcript_viewer import TranscriptViewer, EditTimestampDialog

    segs = [{"start": 1.0, "end": 2.0, "text": "a"}]
    p = tmp_path / "ets_bad.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            dlg = EditTimestampDialog(viewer, 0)
            dlg.start_var.set("00:00:05.000")
            dlg.end_var.set("00:00:03.000")  # end before start
            dlg._save()
            assert viewer.segments[0]["start"] == 1.0
            assert viewer.segments[0]["end"] == 2.0
            assert viewer._dirty is False
            assert "after start" in dlg.error_var.get()

            # Garbage input also rejected, not crashed.
            dlg.start_var.set("garbage")
            dlg.end_var.set("00:00:03.000")
            dlg._save()
            assert viewer.segments[0]["start"] == 1.0
            assert viewer._dirty is False
        finally:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_timing_warning_tag_after_edit(tmp_path):
    """After an edit makes a segment overlap its neighbour, the tree
    row must carry the 'ts_warn' tag; a clean edit must not."""
    from app.dialogs.transcript_viewer import TranscriptViewer, EditTimestampDialog

    segs = [
        {"start": 0.0, "end": 2.0, "text": "a"},
        {"start": 5.0, "end": 7.0, "text": "b"},
    ]
    p = tmp_path / "ets_warn.json"
    p.write_text(json.dumps(segs), encoding="utf-8")

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            children = viewer.tree.get_children()
            assert "ts_warn" not in viewer.tree.item(children[1], "tags")

            # Edit segment 1 to start before segment 0's end (1.0 < 2.0).
            dlg = EditTimestampDialog(viewer, 1)
            dlg.start_var.set("00:00:01.000")
            dlg.end_var.set("00:00:07.000")
            dlg._save()

            children = viewer.tree.get_children()
            assert "ts_warn" in viewer.tree.item(children[1], "tags")
        finally:
            from app.dialogs import transcript_viewer as tv_mod
            tv_mod.messagebox.askyesnocancel = lambda *a, **kw: False  # type: ignore[attr-defined]
            viewer._on_close()
    finally:
        root.destroy()


def test_fmt_mmss_basic_and_hour_rollover():
    from app.dialogs.transcript_viewer import _fmt_mmss

    assert _fmt_mmss(0) == "00:00"
    assert _fmt_mmss(1000) == "00:01"
    assert _fmt_mmss(65000) == "01:05"
    assert _fmt_mmss(59000) == "00:59"
    # Past an hour switches to H:MM:SS form.
    assert _fmt_mmss(3661000) == "1:01:01"


def test_fmt_mmss_guards_unknown_length():
    """libvlc returns -1 / 0 for an unknown time or length — those must
    collapse to 00:00, never a negative clock."""
    from app.dialogs.transcript_viewer import _fmt_mmss

    assert _fmt_mmss(-1) == "00:00"
    assert _fmt_mmss(-50000) == "00:00"
    assert _fmt_mmss(0) == "00:00"


def test_slider_fraction_round_trip_and_clamp():
    from app.dialogs.transcript_viewer import (
        _SEEK_SLIDER_MAX,
        _fraction_to_slider,
        _slider_to_fraction,
    )

    assert _slider_to_fraction(0) == 0.0
    assert _slider_to_fraction(_SEEK_SLIDER_MAX) == 1.0
    assert _slider_to_fraction(_SEEK_SLIDER_MAX / 2) == 0.5
    # Out-of-range slider values clamp to the valid libvlc 0..1 domain.
    assert _slider_to_fraction(-100) == 0.0
    assert _slider_to_fraction(_SEEK_SLIDER_MAX * 2) == 1.0

    assert _fraction_to_slider(0.0) == 0.0
    assert _fraction_to_slider(1.0) == float(_SEEK_SLIDER_MAX)
    assert _fraction_to_slider(0.25) == _SEEK_SLIDER_MAX * 0.25
    # libvlc occasionally reports a position slightly past 1.0 near EOF.
    assert _fraction_to_slider(1.5) == float(_SEEK_SLIDER_MAX)
    assert _fraction_to_slider(-0.5) == 0.0


def test_clamp_time_ms_skip_arithmetic():
    from app.dialogs.transcript_viewer import _clamp_time_ms

    # Forward skip in the middle of the media.
    assert _clamp_time_ms(10_000, 5_000, 60_000) == 15_000
    # Back-skip before the start floors at 0.
    assert _clamp_time_ms(2_000, -5_000, 60_000) == 0
    # Forward skip past the end caps at total-1 (libvlc rejects == length).
    assert _clamp_time_ms(58_000, 10_000, 60_000) == 59_999
    # Unknown length (libvlc -1 / 0) only enforces the lower bound.
    assert _clamp_time_ms(10_000, 5_000, -1) == 15_000
    assert _clamp_time_ms(10_000, 5_000, 0) == 15_000
    assert _clamp_time_ms(1_000, -5_000, 0) == 0


# ---------- chapters tab ----------------------------------------------------


SAMPLE_CHAPTERS = [
    {"index": 0, "title": "Intro", "start": 0.0, "end": 1.5,
     "segment_start": 0, "segment_end": 0},
    {"index": 1, "title": "Main topic", "start": 1.5, "end": 5.0,
     "segment_start": 1, "segment_end": 2},
]


def test_viewer_with_no_chapters_sidecar_shows_empty_hint(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert viewer.chapters == []
            assert viewer._chapters_tree.winfo_manager() == ""
            assert viewer._chapters_empty_label.winfo_manager() == "pack"
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_loads_chapters_sidecar_into_tree(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    base, _ = os.path.splitext(sample_json)
    with open(base + ".chapters.json", "w", encoding="utf-8") as f:
        json.dump(SAMPLE_CHAPTERS, f)

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert len(viewer.chapters) == 2
            rows = viewer._chapters_tree.get_children()
            assert len(rows) == 2
            assert viewer._chapters_tree.item(rows[0], "values") == ("00:00:00", "Intro")
            assert viewer._chapters_tree.item(rows[1], "values") == ("00:00:01", "Main topic")
            assert viewer._chapters_tree.winfo_manager() == "pack"
            assert viewer._chapters_empty_label.winfo_manager() == ""
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_chapter_select_selects_nearest_segment(sample_json):
    """Exercises _select_segment_near directly — the logic a real
    <<TreeviewSelect>> on the Chapters tab drives via _on_chapter_select.
    No VLC in CI, so _seek_to() is a separate guarded no-op not covered
    here."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    base, _ = os.path.splitext(sample_json)
    with open(base + ".chapters.json", "w", encoding="utf-8") as f:
        json.dump(SAMPLE_CHAPTERS, f)

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            # Chapter 1 starts at 1.5s -> the segment starting at 1.5s (iid "1").
            viewer._select_segment_near(1.5)
            assert viewer.tree.selection() == ("1",)
            # Chapter 0 starts at 0.0s -> the first segment (iid "0").
            viewer._select_segment_near(0.0)
            assert viewer.tree.selection() == ("0",)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_corrupt_chapters_sidecar_degrades_to_empty_list(sample_json):
    base, _ = os.path.splitext(sample_json)
    with open(base + ".chapters.json", "w", encoding="utf-8") as f:
        f.write("not valid json{{{")
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert viewer.chapters == []
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_initial_seek_seconds_selects_nearest_segment_on_open(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json, initial_seek_seconds=4.0)
        viewer.withdraw()
        try:
            # 4.0s falls inside the third segment (3.0-5.0s, iid "2").
            assert viewer.tree.selection() == ("2",)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


# ---------- AI panel ---------------------------------------------------------


def test_full_transcript_text_joins_non_empty_segments(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            text = viewer._full_transcript_text()
            assert text == "Hello world\nSecond segment\nThird with no speaker"
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_ai_status_shows_off_when_ai_disabled(sample_json):
    """The plain tk.Tk() root used in every test here has no app_config
    attribute, so _app_config() falls back to {} -- ai_enabled defaults
    False, same as a real App whose config has the AI Layer off."""
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert "off" in viewer._ai_status_var.get().lower()
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_ai_status_reflects_remote_provider_when_configured(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    root.app_config = {  # type: ignore[attr-defined]
        "ai_enabled": True,
        "llm_provider": "remote",
        "llm_remote_model": "gpt-4o-mini",
    }
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            status = viewer._ai_status_var.get()
            assert "remote" in status.lower()
            assert "gpt-4o-mini" in status
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_get_llm_runner_reports_ai_disabled(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            runner, err = viewer._get_llm_runner()
            assert runner is None
            assert "AI tools are off" in err
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_get_llm_runner_reports_remote_not_configured(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    root.app_config = {  # type: ignore[attr-defined]
        "ai_enabled": True, "llm_provider": "remote",
        "llm_remote_base_url": "", "llm_remote_model": "",
    }
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            runner, err = viewer._get_llm_runner()
            assert runner is None
            assert "Remote LLM isn't configured" in err
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_get_llm_runner_caches_across_calls(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    root.app_config = {  # type: ignore[attr-defined]
        "ai_enabled": True, "llm_provider": "remote",
        "llm_remote_base_url": "https://api.openai.com/v1",
        "llm_remote_model": "gpt-4o-mini", "llm_remote_api_key": "sk-x",
    }
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            runner1, _err1 = viewer._get_llm_runner()
            runner2, _err2 = viewer._get_llm_runner()
            assert runner1 is not None
            assert runner1 is runner2  # same cached instance, not rebuilt
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_bilingual_button_disabled_while_ai_busy(sample_json):
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    root.app_config = {"ai_enabled": True}  # type: ignore[attr-defined]
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert "disabled" not in viewer._ai_summarise_btn.state()
            viewer._set_ai_buttons_busy(True)
            assert "disabled" in viewer._ai_summarise_btn.state()
            assert "disabled" in viewer._ai_bilingual_btn.state()
            viewer._set_ai_buttons_busy(False)
            assert "disabled" not in viewer._ai_summarise_btn.state()
        finally:
            viewer._on_close()
    finally:
        root.destroy()


# ---------- playback degradation (missing media / VLC init failure) ----------


def _assert_transport_disabled(viewer):
    assert "disabled" in viewer.play_btn.state()
    assert "disabled" in viewer.seek_scale.state()
    for b in viewer._skip_btns:
        assert "disabled" in b.state()


def test_viewer_disables_transport_when_no_media_found(sample_json, monkeypatch):
    """VLC available but no media file next to the JSON: the embedded
    player is never built, so Play and the transport bar must be greyed
    out instead of silently doing nothing."""
    from app.dialogs import transcript_viewer as tv_mod
    from app.dialogs.transcript_viewer import TranscriptViewer

    monkeypatch.setattr(tv_mod, "_try_load_vlc", lambda: (object(), ""))

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            assert viewer.media_path is None
            _assert_transport_disabled(viewer)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_viewer_disables_transport_when_vlc_init_fails(tmp_path, monkeypatch):
    """python-vlc imports fine but Instance() blows up: the viewer must
    fall back to the system-player path with the whole transport bar
    disabled, not leave dead controls enabled."""
    from app.dialogs import transcript_viewer as tv_mod
    from app.dialogs.transcript_viewer import TranscriptViewer

    class _BoomVLC:
        def Instance(self, *_a, **_kw):
            raise RuntimeError("vlc instance boom")

    media = tmp_path / "clip.mp4"
    media.write_bytes(b"")
    p = tmp_path / "clip.json"
    p.write_text(json.dumps(SAMPLE_SEGMENTS), encoding="utf-8")
    monkeypatch.setattr(tv_mod, "_try_load_vlc", lambda: (_BoomVLC(), ""))

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, str(p))
        viewer.withdraw()
        try:
            assert viewer.media_path is not None
            assert viewer.vlc_player is None
            _assert_transport_disabled(viewer)
        finally:
            viewer._on_close()
    finally:
        root.destroy()


# ---------- deferred VLC window bind (unmapped window at construction) ----------


class _FakePlayer:
    def __init__(self):
        self.hwnd_calls: list[int] = []
        self.play_calls = 0

    def set_media(self, _m):
        pass

    def set_rate(self, _rate):
        return 0

    def set_hwnd(self, h):
        self.hwnd_calls.append(h)

    set_xwindow = set_nsobject = set_hwnd

    def play(self):
        self.play_calls += 1

    def pause(self):
        pass

    def stop(self):
        pass

    def release(self):
        pass

    def is_playing(self):
        return False

    def get_time(self):
        return 0

    def get_length(self):
        return 0

    def get_position(self):
        return 0.0

    def set_time(self, _ms):
        pass


class _FakeVLC:
    def __init__(self):
        self.player = _FakePlayer()

    def Instance(self, *_a, **_kw):  # noqa: N802 - mirrors python-vlc
        outer = self

        class _Inst:
            def media_player_new(self):
                return outer.player

            def media_new(self, _p):
                return object()

            def release(self):
                pass

        return _Inst()


def _viewer_with_fake_vlc(tmp_path, monkeypatch, root, load=None):
    from app.dialogs import transcript_viewer as tv_mod

    fake = _FakeVLC()
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"")
    p = tmp_path / "clip.json"
    p.write_text(json.dumps(SAMPLE_SEGMENTS), encoding="utf-8")
    monkeypatch.setattr(tv_mod, "_try_load_vlc", load or (lambda: (fake, "")))
    return fake, tv_mod.TranscriptViewer(root, str(p))


def test_play_looks_for_vlc_again(tmp_path, monkeypatch):
    """VLC installed while the transcript is open: Play finds it and starts at the chosen line."""
    from app.dialogs import transcript_viewer as tv_mod

    said, seeks = [], []
    monkeypatch.setattr(tv_mod, "notify", lambda _window, text, *_kind: said.append(text))
    root = tk.Tk()
    try:
        fake, viewer = _viewer_with_fake_vlc(
            tmp_path, monkeypatch, root, lambda: (None, "VLC is missing"))
        try:
            root.update()
            assert "disabled" not in viewer.play_btn.state()
            assert "disabled" in viewer.seek_scale.state()
            viewer.play_btn.invoke()  # still missing
            assert said == ["VLC is missing"] and viewer._vlc_note.winfo_ismapped()
            viewer._set_active_segment(1)
            fake.player.set_time = seeks.append
            monkeypatch.setattr(tv_mod, "_try_load_vlc", lambda: (fake, ""))
            viewer.play_btn.invoke()
            assert fake.player.hwnd_calls == [viewer.video_canvas.winfo_id()]
            assert fake.player.play_calls == 1
            assert seeks == [1500]
            assert not viewer._vlc_note.winfo_ismapped()
            assert "disabled" not in viewer.seek_scale.state()
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def _pump(root, rounds=30):
    import time

    for _ in range(rounds):
        _update(root)
        time.sleep(0.01)


def test_vlc_bind_waits_for_unmapped_window_then_attaches(tmp_path, monkeypatch):
    """The bind runs before the window is mapped. It must not call set_hwnd on the
    unmapped canvas, must not drop the player, and must attach once the window appears."""
    import time

    root = tk.Tk()
    root.withdraw()
    try:
        fake, viewer = _viewer_with_fake_vlc(tmp_path, monkeypatch, root)
        viewer.withdraw()
        try:
            _pump(root)
            assert not viewer.video_canvas.winfo_ismapped()
            assert fake.player.hwnd_calls == []  # never bound on an unmapped window
            assert viewer.vlc_player is fake.player  # not given up on
            assert "disabled" in viewer.play_btn.state()
            # Controls are inert while waiting: no libvlc window of its own.
            viewer._toggle_play()
            viewer._on_segment_double_click(None)
            assert fake.player.play_calls == 0
            # The window appears: the bind happens, controls come alive.
            root.deiconify()
            viewer.deiconify()
            for _ in range(100):
                _update(root)
                if fake.player.hwnd_calls:
                    break
                if sys.platform == "darwin":
                    time.sleep(0.01)
            assert fake.player.hwnd_calls == [viewer.video_canvas.winfo_id()]
            assert fake.player.hwnd_calls[0] != 0
            assert "disabled" not in viewer.play_btn.state()
            viewer._toggle_play()
            assert fake.player.play_calls == 1
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_vlc_bind_gives_up_after_bounded_tries(tmp_path, monkeypatch):
    """A window that never appears ends in the system-player fallback, with no bind."""
    from app.dialogs import transcript_viewer as tv_mod

    monkeypatch.setattr(tv_mod, "_VLC_BIND_MAX_TRIES", 3)
    monkeypatch.setattr(tv_mod, "_VLC_BIND_RETRY_MS", 1)
    root = tk.Tk()
    root.withdraw()
    try:
        fake, viewer = _viewer_with_fake_vlc(tmp_path, monkeypatch, root)
        viewer.withdraw()
        try:
            _pump(root)
            assert fake.player.hwnd_calls == []
            assert viewer.vlc_player is None
            _assert_transport_disabled(viewer)
            viewer._toggle_play()  # harmless no-op
            assert fake.player.play_calls == 0
        finally:
            viewer._on_close()
    finally:
        root.destroy()


# ---------- right-click menu lifecycle ----------------------------------------


def test_right_click_menu_reused_and_destroyed_with_viewer(sample_json, monkeypatch):
    """Keep one live menu across clicks, with only the current row's entries."""
    import types

    from app.dialogs import transcript_viewer as tv_mod
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            monkeypatch.setattr(tv_mod.tk.Menu, "tk_popup", lambda self, x, y: None)
            monkeypatch.setattr(viewer.tree, "identify_row", lambda _y: "0")
            for _ in range(3):
                viewer._on_segment_right_click(
                    types.SimpleNamespace(y=10, x_root=0, y_root=0)
                )
            # Let the old timer run if the popup regresses to timed teardown.
            root.after(400, root.quit)
            root.mainloop()
            leftover = [
                child for child in viewer.winfo_children()
                if isinstance(child, tk.Menu)
            ]
            assert leftover == [viewer._row_menu]
            menu = leftover[0]
            assert menu.index("end") == 11
            assert menu.entrycget(11, "label") == tv_mod._("Transcribe this part again…")
            assert menu.entrycget(2, "label") == tv_mod._("Suggest names")
            assert menu.entrycget(4, "label") == tv_mod._("Correct by ear")
            assert menu.entrycget(0, "label") == tv_mod._("Change speaker on this line…")
        finally:
            viewer._on_close()
        assert not menu.winfo_exists()
    finally:
        root.destroy()


def test_right_click_menu_entry_runs_after_popup_returns(sample_json, monkeypatch):
    """On Windows a chosen entry's command runs from the event queue AFTER
    tk_popup returns. Destroying the menu right after tk_popup dropped that
    command: Rename, Edit timestamp and Copy text did nothing."""
    import types

    from app.dialogs import transcript_viewer as tv_mod
    from app.dialogs.transcript_viewer import TranscriptViewer

    root = tk.Tk()
    root.withdraw()
    try:
        viewer = TranscriptViewer(root, sample_json)
        viewer.withdraw()
        try:
            copied: list[str] = []
            monkeypatch.setattr(viewer, "_copy_to_clipboard", copied.append)

            def popup_then_copy(self, x, y):
                # like the Windows menu loop: the choice arrives as a queued event
                self.after(250, lambda: self.invoke("Copy text"))

            monkeypatch.setattr(tv_mod.tk.Menu, "tk_popup", popup_then_copy)
            monkeypatch.setattr(viewer.tree, "identify_row", lambda _y: "0")
            viewer._on_segment_right_click(types.SimpleNamespace(y=10, x_root=0, y_root=0))
            root.after(400, root.quit)
            root.mainloop()
            assert copied, "the Copy text entry never ran"
        finally:
            viewer._on_close()
    finally:
        root.destroy()


def test_strip_fillers_tidies_unspaced_dash_pair():
    """A filler framed by dashes that touch the words around it
    ("hello—um—world") must not leave doubled dashes behind: the
    dash-pair cleanup names "–" and "—" too, not only the spaced
    hyphen case ("so - um - then" -> "so - then")."""
    from app.dialogs.transcript_viewer import _strip_fillers, _filler_regex

    pat = _filler_regex()
    assert _strip_fillers("hello—um—world", pat) == "hello—world"
    assert _strip_fillers("hello–um–world", pat) == "hello–world"
    # The documented spaced-hyphen case still works.
    assert _strip_fillers("so - um - then", pat) == "so - then"


def test_quality_panel_refresh_select_and_non_destructive(tmp_path):
    from app.dialogs.transcript_viewer import TranscriptViewer

    segments = [
        {"start": 9.125, "end": 9.5, "text": "A caption that is much too fast to read."},
        {"start": 9.25, "end": 12.0, "text": "Second cue"},
    ]
    path = tmp_path / "quality.json"
    original = json.dumps(segments)
    path.write_text(original, encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    viewer = TranscriptViewer(root, str(path), language="en")
    try:
        assert any(issue.code == "overlap" and issue.index == 1 for issue in viewer._qc_issues)
        target = next(str(i) for i, issue in enumerate(viewer._qc_issues) if issue.code == "overlap")
        viewer.search_var.set("too fast")
        seeks = []
        viewer._seek_to = seeks.append
        viewer._qc_tree.selection_set(target)
        viewer._on_qc_select(None)
        assert viewer.tree.selection() == ("1",)
        assert viewer.tree.focus() == "1"
        assert seeks[-1] == 9.25
        assert viewer.segments == segments
        assert not viewer._dirty
        assert path.read_text(encoding="utf-8") == original
        from app.dialogs.transcript_viewer import EditTimestampDialog
        edit = EditTimestampDialog(viewer, 1)
        edit.start_var.set("10.0")
        edit._save()
        assert not any(issue.code == "overlap" for issue in viewer._qc_issues)
    finally:
        viewer.destroy()
        root.destroy()


def test_quality_preview_undo_and_save_regenerates_multiline_exports(tmp_path, monkeypatch):
    from app.dialogs import transcript_viewer as tv, viewer_exports

    parts = ("今天天气非常好", "我们一起去", "公园散步吧")
    segments = [{
        "start": 1.0, "end": 6.0, "text": "".join(parts),
        "words": [{"word": word, "start": i + 1.0, "end": i + 2.0, "probability": 0.99}
                  for i, word in enumerate(parts)],
    }]
    path = tmp_path / "字幕 فارسی.json"
    path.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
    for fmt in ("srt", "vtt"):
        path.with_suffix(f".{fmt}").write_bytes(viewer_exports.render_bytes(fmt, segments, ""))
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **k: pytest.fail(str(a[1:])))
    root = tk.Tk()
    root.withdraw()
    viewer = tv.TranscriptViewer(root, str(path), language="zh")
    try:
        row = next(str(i) for i, issue in enumerate(viewer._qc_issues)
                   if issue.code == "line_too_long")
        assert viewer._qc_apply_break_btn.instate(["disabled"])
        viewer._qc_tree.selection_set(row)
        viewer._on_qc_select(None)
        expected = parts[0] + "\n" + "".join(parts[1:])
        assert viewer._qc_preview_var.get().endswith(expected)
        assert viewer._qc_apply_break_btn.instate(["!disabled"])
        assert viewer.segments == segments

        viewer._qc_apply_break_btn.invoke()
        assert viewer.segments[0]["text"] == expected
        assert viewer.tree.item("0", "values")[2] == expected.replace("\n", "")
        assert viewer._qc_apply_break_btn.instate(["disabled"])
        assert json.loads(path.read_text(encoding="utf-8")) == segments
        viewer._undo_edit()
        assert viewer.segments == segments
        viewer._redo_edit()
        viewer._save_changes()
        assert viewer._export_idle.wait(HANG_TIMEOUT)
        saved = viewer_exports.segments_from_json(path.read_text(encoding="utf-8"))
        assert saved == [{
            **segments[0],
            "text": expected,
            "unspaced_break": {"offset": len(parts[0]), "edge": parts[0][-1] + parts[1][0]},
        }]
        assert path.with_suffix(".srt").read_text(encoding="utf-8") == (
            f"1\n00:00:01,000 --> 00:00:06,000\n{expected}\n"
        )
        assert path.with_suffix(".vtt").read_text(encoding="utf-8") == (
            f"WEBVTT\n\n00:00:01.000 --> 00:00:06.000\n<c>{parts[0]}</c>\n"
            f"<00:00:02.000><c>{parts[1]}</c><00:00:03.000><c>{parts[2]}</c>\n"
        )
    finally:
        viewer.destroy()
        root.destroy()


def test_quality_language_thresholds_and_empty_state(tmp_path):
    from app.dialogs.transcript_viewer import TranscriptViewer

    path = tmp_path / "language.json"
    path.write_text(json.dumps([{"start": 0, "end": 2, "text": "x" * 18}]), encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    viewer = TranscriptViewer(root, str(path), language="ja-JP")
    try:
        assert any(issue.code == "line_too_long" for issue in viewer._qc_issues)
        viewer._qc_language_var.set("General")
        viewer._refresh_quality()
        assert viewer._qc_issues == []
        assert "No findings" in viewer._qc_summary_var.get()
        viewer.segments = []
        viewer._populate_listbox()
        assert "No cues" in viewer._qc_summary_var.get()
    finally:
        viewer.destroy()
        root.destroy()



def test_quality_report_handles_malformed_fields_without_rewriting(tmp_path):
    from app.dialogs.transcript_viewer import TranscriptViewer

    segments = [{"start": "invalid", "end": None, "text": {"foreign": "shape"}},
                {"start": 1, "end": 2, "text": None}]
    path = tmp_path / "malformed.json"
    original = json.dumps(segments)
    path.write_text(original, encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    viewer = TranscriptViewer(root, str(path))
    try:
        assert any(issue.code == "bad_timing" for issue in viewer._qc_issues)
        assert sum(issue.code == "empty_text" for issue in viewer._qc_issues) == 2
        assert viewer.segments == segments
        assert path.read_text(encoding="utf-8") == original
        assert not viewer._dirty
    finally:
        viewer.destroy()
        root.destroy()


@pytest.mark.parametrize("start", [None, "invalid", -1, 1e308])
def test_quality_select_invalid_timing_reveals_cue_without_seek(tmp_path, start):
    from app.dialogs.transcript_viewer import TranscriptViewer

    path = tmp_path / "invalid-timing.json"
    path.write_text(json.dumps([{"start": start, "end": start, "text": "x"}]), encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    viewer = TranscriptViewer(root, str(path))
    try:
        seeks = []
        viewer._seek_to = seeks.append
        viewer._qc_tree.selection_set("0")
        viewer._on_qc_select(None)
        viewer.update()
        assert viewer.tree.selection() == ("0",)
        assert seeks == []
        assert "invalid or out of range" in viewer._qc_detail_var.get()
    finally:
        viewer.destroy()
        root.destroy()


def test_right_to_left_lines_are_in_reading_order_in_the_list_and_the_caption(monkeypatch) -> None:
    from app import i18n
    from app.dialogs import transcript_viewer as tv
    from app.i18n import RLE, plain

    for module in (i18n, tv):  # a system whose Tk orders the text itself (Linux: test_shaped_rows.py)
        monkeypatch.setattr(module, "SHAPED_PLATFORMS", frozenset())
    line = "این متن را Whisper Large نوشت."
    assert tv._in_reading_order(line).startswith(RLE) and plain(tv._in_reading_order(line)) == line
    english = "He said سلام to us."
    assert tv._in_reading_order(english) == english
