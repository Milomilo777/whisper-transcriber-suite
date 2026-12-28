"""Transcript viewer: edits reach the subtitle files, never get lost, never delete real words.

Covers the fillers (per language, whole words, punctuation kept), Save keeping the
SRT/VTT/ASS next to the JSON in step (and leaving files edited elsewhere alone), the
"Open in Subtitle Edit" button with unsaved edits or no subtitle file, one viewer per
JSON, a JSON changed on disk after loading, non-string segment fields, and Replace
changing only the selected occurrence.
"""
from __future__ import annotations

import json
import os
import sys
import time
from types import SimpleNamespace
from typing import Any

import pytest
from tests.timing import HANG_TIMEOUT

tk = pytest.importorskip("tkinter")

from app.dialogs import transcript_viewer as tv  # noqa: E402
from core import subtitle_edit as se  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    got: list[tuple[str, str]] = []
    monkeypatch.setattr(tv, "notify", lambda _w, text, kind="info", **_k: got.append((text, kind)))
    return got


def _segments() -> list[dict[str, Any]]:
    return [
        {"start": 0.0, "end": 1.25, "text": "Hello world"},
        {"start": 1.25, "end": 3.5, "text": "Second line here"},
    ]


def _write_outputs(tmp_path, formats: list[str]) -> str:
    """The transcriber's own writer, so the files match what a real run leaves."""
    from core.transcriber import _write_outputs as write_outputs

    base = str(tmp_path / "talk")
    written = write_outputs(base, _segments(), str(tmp_path / "talk.mp4"), formats)
    return next(p for p in written if p.endswith(".json"))


def _open(root, json_path: str, **kwargs: Any) -> tv.TranscriptViewer:
    viewer = tv.TranscriptViewer(root, json_path, **kwargs)
    viewer.withdraw()
    viewer._finish_exports()  # the open-time check of the exports runs in a worker
    return viewer


def _close(viewer: tv.TranscriptViewer) -> None:
    viewer._dirty = False
    viewer._on_close()


def _edit_first_segment(viewer: tv.TranscriptViewer, text: str) -> None:
    viewer._apply_cue_text(0, text, "Edit cue")


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# --- Remove fillers ------------------------------------------------------------


@pytest.mark.parametrize(("language", "text"), [
    ("de", "Er ist müde."),
    ("nl", "Het is er niet."),
    ("da", "Han er her."),
    ("no", "Det er bra."),
    ("en", "Mm-hmm, uh-huh."),
    ("en", "The eraser is here."),
    ("en", "Write to user@um.com today."),
    ("en", "Play um.mp3 now."),
    ("en", "See um/er.txt here."),
])
def test_fillers_keep_real_words(language: str, text: str) -> None:
    pattern = tv._filler_regex(tv._filler_words_for(language))
    assert tv._strip_fillers(text, pattern) == text


@pytest.mark.parametrize(("language", "text", "expected"), [
    ("en", "Hello um, world", "Hello, world"),
    ("en", "Hello, um, world", "Hello, world"),
    ("en", "Hello um. Bye", "Hello. Bye"),
    ("en", "Hello, um.", "Hello."),
    ("en", "Um, so we start.", "so we start."),
    ("en", "Are you uh sure?", "Are you sure?"),
    ("de", "Ich äh weiß es nicht.", "Ich weiß es nicht."),
    ("fr", "Je pense, euh, que oui.", "Je pense, que oui."),
    # Punctuation around the filler (reviewer round 1).
    ("en", '"Um, hello"', '"hello"'),
    ("en", "Hello. Um, world", "Hello. world"),
    ("en", "(um) hello", "hello"),
    ("en", "so - um - then", "so - then"),
    ("en", 'Hello, "um," world', "Hello, world"),
    ("en", '"yes", "um, no"', '"yes", "no"'),
    ("en", '"yes", "um"', '"yes",'),
    # Marks the text itself opens with stay; only marks the filler exposed go.
    ("en", "... um, well", "... well"),
    ("en", "...and then um we go", "...and then we go"),
    ("en", "?! um what", "?! what"),
    ("en", "Um. So", "So"),
])
def test_fillers_are_removed_with_punctuation_kept(language: str, text: str, expected: str) -> None:
    pattern = tv._filler_regex(tv._filler_words_for(language))
    assert tv._strip_fillers(text, pattern) == expected


@pytest.mark.parametrize("language", [None, "", "auto", "fa", "xx"])
def test_no_filler_list_for_unknown_languages(language: str | None) -> None:
    assert tv._filler_words_for(language) == ()


@pytest.mark.parametrize("language", ["en", "EN", "en-US", "en_GB", "English"])
def test_language_spellings_find_the_list(language: str) -> None:
    assert "um" in tv._filler_words_for(language)


def test_viewer_without_language_removes_nothing(root, tmp_path, notices, monkeypatch) -> None:
    path = tmp_path / "de.json"
    path.write_text(json.dumps([{"start": 0, "end": 1, "text": "Er ist um da."}]), encoding="utf-8")
    asked: list[Any] = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: asked.append(a) or True)
    viewer = _open(root, str(path))
    try:
        viewer._remove_fillers()
        assert viewer.segments[0]["text"] == "Er ist um da."
        assert viewer._dirty is False and asked == []
        assert notices[-1][1] == "warning" and "language" in notices[-1][0]
    finally:
        _close(viewer)


def test_german_viewer_removes_aeh_but_not_er(root, tmp_path, notices, monkeypatch) -> None:
    path = tmp_path / "de.json"
    path.write_text(json.dumps([{"start": 0, "end": 1, "text": "Er ist äh müde."}]), encoding="utf-8")
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: True)
    viewer = _open(root, str(path), language="de")
    try:
        viewer._remove_fillers()
        assert viewer.segments[0]["text"] == "Er ist müde."
    finally:
        _close(viewer)


# --- Save keeps the subtitle files in step -------------------------------------


def test_save_rewrites_the_matching_subtitle_files(root, tmp_path, notices) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "vtt", "ass", "json"])
    viewer = _open(root, json_path)
    try:
        assert len(viewer._synced_siblings) == 3
        _edit_first_segment(viewer, "Edited in the viewer")
        viewer._save_changes()
        viewer._finish_exports()
        for ext in ("srt", "vtt", "ass"):
            body = _read(str(tmp_path / f"talk.{ext}"))
            assert "Edited in the viewer" in body and "Hello world" not in body
        assert notices[-1][1] == "success" and "talk.srt" in notices[-1][0]
        # A second save keeps them in step too.
        _edit_first_segment(viewer, "Edited twice")
        viewer._save_changes()
        viewer._finish_exports()
        assert "Edited twice" in _read(str(tmp_path / "talk.srt"))
    finally:
        _close(viewer)


def test_save_leaves_a_subtitle_file_edited_elsewhere_alone(root, tmp_path, notices) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "vtt", "json"])
    srt = str(tmp_path / "talk.srt")
    viewer = _open(root, json_path)
    try:
        # Subtitle Edit saves the SRT while the viewer is open.
        hand_edit = _read(srt).replace("Hello world", "Fixed in Subtitle Edit")
        with open(srt, "w", encoding="utf-8", newline="\n") as f:
            f.write(hand_edit)
        os.utime(srt, ns=(os.stat(srt).st_atime_ns, os.stat(srt).st_mtime_ns + 5_000_000))
        _edit_first_segment(viewer, "Edited in the viewer")
        viewer._save_changes()
        viewer._finish_exports()
        assert _read(srt) == hand_edit
        assert "Edited in the viewer" in _read(str(tmp_path / "talk.vtt"))
        assert any(kind == "warning" and "talk.srt" in text for text, kind in notices)
    finally:
        _close(viewer)


def test_subtitle_file_that_differs_at_load_is_not_rewritten(root, tmp_path, notices) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "json"])
    srt = str(tmp_path / "talk.srt")
    hand_edit = _read(srt).replace("Second line here", "Edited before opening")
    with open(srt, "w", encoding="utf-8", newline="\n") as f:
        f.write(hand_edit)
    viewer = _open(root, json_path)
    try:
        assert viewer._synced_siblings == {}
        _edit_first_segment(viewer, "Viewer edit")
        viewer._save_changes()
        viewer._finish_exports()
        assert _read(srt) == hand_edit
    finally:
        _close(viewer)


def test_crlf_and_bom_subtitle_files_still_count_as_matching(root, tmp_path) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "json"])
    srt = str(tmp_path / "talk.srt")
    body = _read(srt)
    with open(srt, "wb") as f:
        f.write(b"\xef\xbb\xbf" + body.replace("\n", "\r\n").encode("utf-8"))
    viewer = _open(root, json_path)
    try:
        assert list(viewer._synced_siblings) == [srt]
    finally:
        _close(viewer)


# --- Open in Subtitle Edit -------------------------------------------------------


@pytest.fixture
def se_calls(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    got: list[Any] = []
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, cfg, path: got.append(path))
    monkeypatch.setattr(se, "find_subtitle_edit", lambda *a, **k: r"C:\SE\SubtitleEdit.exe")
    return got


def test_subtitle_edit_after_yes_shows_the_unsaved_edits(root, tmp_path, notices, se_calls, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "json"])
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **k: True)
    launched = []
    record = tv.subtitle_edit_ui.open_in_subtitle_edit

    def capture(parent, cfg, path):
        launched.append(_read(path))
        record(parent, cfg, path)

    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit", capture)
    viewer = _open(root, json_path)
    try:
        _edit_first_segment(viewer, "Unsaved edit")
        viewer._open_in_subtitle_edit()
        # A pending save defers the launch to a Tk timer.
        deadline = time.monotonic() + HANG_TIMEOUT
        while not se_calls and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert se_calls == [str(tmp_path / "talk.srt")]
        assert "Unsaved edit" in launched[0]
        assert "Unsaved edit" in _read(se_calls[0])
        assert viewer._dirty is False
    finally:
        _close(viewer)


def test_subtitle_edit_cancel_opens_nothing(root, tmp_path, notices, se_calls, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "json"])
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **k: None)
    viewer = _open(root, json_path)
    try:
        _edit_first_segment(viewer, "Unsaved edit")
        viewer._open_in_subtitle_edit()
        assert se_calls == [] and viewer._dirty is True
    finally:
        _close(viewer)


def test_subtitle_edit_no_opens_the_saved_version(root, tmp_path, notices, se_calls, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["srt", "json"])
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **k: False)
    viewer = _open(root, json_path)
    try:
        _edit_first_segment(viewer, "Unsaved edit")
        viewer._open_in_subtitle_edit()
        assert "Hello world" in _read(se_calls[0]) and viewer._dirty is True
    finally:
        _close(viewer)


def test_json_only_output_gets_an_srt_for_subtitle_edit(root, tmp_path, notices, se_calls, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["json"])
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda *a, **k: False)
    viewer = _open(root, json_path)
    try:
        _edit_first_segment(viewer, "Unsaved edit")
        viewer._open_in_subtitle_edit()
        srt = str(tmp_path / "talk.srt")
        assert se_calls == [srt]
        # "No" = the saved version: the export comes from the JSON on disk.
        assert "Hello world" in _read(srt) and "Unsaved edit" not in _read(srt)
        # The export matches the JSON, so the next Save keeps it in step.
        viewer._save_changes()
        viewer._finish_exports()
        assert "Unsaved edit" in _read(srt)
    finally:
        _close(viewer)


def test_no_export_when_subtitle_edit_is_missing(root, tmp_path, notices, monkeypatch) -> None:
    got: list[Any] = []
    monkeypatch.setattr(tv.subtitle_edit_ui, "open_in_subtitle_edit",
                        lambda parent, cfg, path: got.append(path))
    monkeypatch.setattr(se, "find_subtitle_edit", lambda *a, **k: None)
    json_path = _write_outputs(tmp_path, ["json"])
    viewer = _open(root, json_path)
    try:
        viewer._open_in_subtitle_edit()
        assert got == [None] and not (tmp_path / "talk.srt").exists()
    finally:
        _close(viewer)


# --- one viewer per JSON, file changed on disk --------------------------------------


def test_second_open_focuses_the_open_viewer(root, tmp_path) -> None:
    json_path = _write_outputs(tmp_path, ["json"])
    first = tv.open_viewer(root, json_path)
    assert first is not None
    try:
        first.withdraw()
        other_spelling = os.path.join(str(tmp_path), ".", os.path.basename(json_path))
        if os.name == "nt":
            other_spelling = other_spelling.upper()
        assert tv.open_viewer(root, other_spelling) is first
    finally:
        _close(first)
    second = tv.open_viewer(root, json_path)
    assert second is not None and second is not first
    _close(second)


@pytest.mark.parametrize("close", [True, False])
def test_draft_must_not_inherit_an_alias(root, tmp_path, notices, close):
    a = _write_outputs(tmp_path, ["json"])
    first = tv.open_viewer(root, a, activate=False)
    b = tmp_path / "می‌خوانم.json"
    b.hardlink_to(a)
    if not close:
        b.write_text(json.dumps([dict(start=0, end=1, text="می‌خوانم")]), encoding="utf-8")
    prepared = tv.prepare_transcript(str(b), object())
    if close:
        _close(first)
    second = tv.open_viewer(root, str(b), prepared=prepared, activate=False)
    assert second is not first and second._registry_key == tv._viewer_path(str(b))
    if close:
        os.unlink(a)
        with open(a, "w", encoding="utf-8") as stream:
            json.dump([dict(start=0, end=1, text="中文")], stream)
        assert tv.open_viewer(root, a, activate=False).segments[0]["text"] == "中文"


def test_viewer_leaves_the_registry_when_its_parent_goes(tmp_path) -> None:
    json_path = _write_outputs(tmp_path, ["json"])
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover
        pytest.skip(f"no Tk display: {e}")
    r.withdraw()
    viewer = tv.open_viewer(r, json_path)
    assert viewer is not None and tv._viewer_key(json_path) in tv._OPEN_VIEWERS
    r.destroy()
    assert tv._viewer_key(json_path) not in tv._OPEN_VIEWERS


def test_a_viewer_that_failed_to_build_is_not_reused(root, tmp_path, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["json"])

    def broken(_self: Any) -> None:
        raise RuntimeError("build failed")

    with monkeypatch.context() as m:
        m.setattr(tv.TranscriptViewer, "_populate_listbox", broken)
        with pytest.raises(RuntimeError):
            tv.open_viewer(root, json_path)
    assert tv._viewer_key(json_path) not in tv._OPEN_VIEWERS
    viewer = tv.open_viewer(root, json_path)
    assert viewer is not None and len(viewer.tree.get_children()) == 2
    _close(viewer)


@pytest.mark.parametrize("overwrite", [False, True])
def test_save_asks_before_overwriting_a_file_changed_on_disk(
    root, tmp_path, notices, monkeypatch, overwrite: bool,
) -> None:
    json_path = _write_outputs(tmp_path, ["json"])
    viewer = _open(root, json_path)
    try:
        other = json.dumps([{"start": 0, "end": 1, "text": "Written by another program"}])
        with open(json_path, "w", encoding="utf-8") as f:
            f.write(other)
        asked: list[Any] = []
        monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: asked.append(a) or overwrite)
        _edit_first_segment(viewer, "Viewer edit")
        viewer._save_changes()
        viewer._finish_exports()
        assert len(asked) == 1
        assert ("Viewer edit" in _read(json_path)) is overwrite
        assert viewer._dirty is (not overwrite)
    finally:
        _close(viewer)


def test_save_without_outside_change_does_not_ask(root, tmp_path, notices, monkeypatch) -> None:
    json_path = _write_outputs(tmp_path, ["json"])
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: pytest.fail("asked"))
    viewer = _open(root, json_path)
    try:
        for text in ("First save", "Second save"):
            _edit_first_segment(viewer, text)
            viewer._save_changes()
            viewer._finish_exports()
            assert text in _read(json_path)
    finally:
        _close(viewer)


# --- odd JSON ----------------------------------------------------------------------


def test_non_string_fields_do_not_crash_the_viewer(root, tmp_path) -> None:
    path = tmp_path / "odd.json"
    path.write_text(json.dumps([
        {"start": 0, "end": 1, "text": 5, "speaker": 7, "words": 3},
        {"start": 1, "end": 2, "text": ["a"], "speaker": {"x": 1}},
    ]), encoding="utf-8")
    viewer = _open(root, str(path))
    try:
        rows = viewer.tree.get_children()
        assert viewer.tree.item(rows[0], "values")[1:] == ("7", "5")
        assert viewer.tree.item(rows[1], "values")[2] == ""
        viewer._update_karaoke(0.5)
    finally:
        _close(viewer)


def test_json_with_a_bom_loads(root, tmp_path) -> None:
    path = tmp_path / "bom.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(_segments()).encode("utf-8"))
    viewer = _open(root, str(path))
    try:
        assert len(viewer.segments) == 2
    finally:
        _close(viewer)


# --- Find and replace ------------------------------------------------------------------


def _dialog(root, tmp_path, texts: list[str]) -> tuple[tv.TranscriptViewer, tv.FindReplaceDialog]:
    path = tmp_path / "fr.json"
    path.write_text(json.dumps(
        [{"start": i, "end": i + 1, "text": t} for i, t in enumerate(texts)]
    ), encoding="utf-8")
    viewer = _open(root, str(path))
    dlg = tv.FindReplaceDialog(viewer)
    dlg.withdraw()
    return viewer, dlg


def test_replace_changes_only_the_selected_occurrence(root, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["a cat and a cat", "one more cat"])
    try:
        dlg.find_var.set("cat")
        dlg.replace_var.set("dog")
        assert dlg.find_next() and (dlg.last_match_idx, dlg.last_match_pos) == (0, 2)
        dlg.replace_current()
        assert viewer.segments[0]["text"] == "a dog and a cat"
        assert (dlg.last_match_idx, dlg.last_match_pos) == (0, 12)
        dlg.replace_current()
        assert viewer.segments[0]["text"] == "a dog and a dog"
        assert (dlg.last_match_idx, dlg.last_match_pos) == (1, 9)
        assert viewer.segments[1]["text"] == "one more cat"
    finally:
        dlg.destroy()
        _close(viewer)


def test_a_new_search_word_forgets_the_old_match(root, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["cat and cab", "the cab"])
    try:
        dlg.find_var.set("cab")
        dlg.find_next()  # selects "cab" at position 8
        dlg.find_var.set("ca")
        dlg.replace_var.set("X")
        dlg.replace_current()  # finds "ca" first, then replaces that one
        assert viewer.segments[0]["text"] == "Xt and cab"
    finally:
        dlg.destroy()
        _close(viewer)


def test_replace_with_text_containing_the_needle_moves_on(root, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["cat cat"])
    try:
        dlg.find_var.set("cat")
        dlg.replace_var.set("cats")
        dlg.find_next()
        dlg.replace_current()
        assert viewer.segments[0]["text"] == "cats cat"
        assert dlg.last_match_pos == 5
    finally:
        dlg.destroy()
        _close(viewer)


def test_find_next_shows_a_row_hidden_by_the_search_filter(root, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["alpha", "beta target"])
    try:
        viewer.search_var.set("alpha")
        assert not viewer.tree.exists("1")
        dlg.find_var.set("target")
        assert dlg.find_next()
        assert viewer.tree.exists("1") and viewer.tree.selection() == ("1",)
    finally:
        dlg.destroy()
        _close(viewer)


# --- The caption under the player follows edits ------------------------------------------


def _caption(viewer: tv.TranscriptViewer) -> str:
    return str(viewer._words_lbl.cget("text"))


def test_replace_all_refreshes_the_caption_of_the_active_segment(root, tmp_path, monkeypatch) -> None:
    """The caption kept "fox" after Replace all had changed the segment to "cat"."""
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["Hello there", "The quick brown fox jumps"])
    try:
        viewer._set_active_segment(1)
        assert _caption(viewer) == "The quick brown fox jumps"
        dlg.find_var.set("fox")
        dlg.replace_var.set("cat")
        dlg.replace_all()
        assert viewer.segments[1]["text"] == "The quick brown cat jumps"
        assert _caption(viewer) == "The quick brown cat jumps"
    finally:
        dlg.destroy()
        _close(viewer)


def test_replace_one_refreshes_the_caption(root, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    viewer, dlg = _dialog(root, tmp_path, ["The quick brown fox"])
    try:
        viewer._set_active_segment(0)
        dlg.find_var.set("fox")
        dlg.replace_var.set("cat")
        assert dlg.find_next()
        dlg.replace_current()
        assert _caption(viewer) == "The quick brown cat"
    finally:
        dlg.destroy()
        _close(viewer)


def test_remove_fillers_refreshes_the_caption(root, tmp_path, monkeypatch, notices) -> None:
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: True)
    path = tmp_path / "f.json"
    path.write_text(json.dumps([{"start": 0, "end": 2, "text": "Well, um, hello"}]), encoding="utf-8")
    viewer = _open(root, str(path), language="en")
    try:
        viewer._set_active_segment(0)
        assert _caption(viewer) == "Well, um, hello"
        viewer._remove_fillers()
        assert _caption(viewer) == viewer.segments[0]["text"] != "Well, um, hello"
    finally:
        _close(viewer)


def test_the_caption_is_cleared_when_no_segment_is_active(root, tmp_path) -> None:
    viewer, dlg = _dialog(root, tmp_path, ["one", "two"])
    try:
        viewer._set_active_segment(1)
        viewer._active_segment_idx = 5  # out of range, e.g. after the list changed
        viewer._populate_listbox()
        assert viewer._active_segment_idx is None and _caption(viewer) == ""
    finally:
        dlg.destroy()
        _close(viewer)


def test_keyboard_focus_on_open_and_find(root, tmp_path, monkeypatch):
    root.deiconify()
    root.update()
    root.focus_force()
    root.update()
    saved = []
    monkeypatch.setattr(tv.TranscriptViewer, "_save_changes", lambda self: saved.append(self))
    viewer = tv.open_viewer(root, _write_outputs(tmp_path, ["json"]))
    assert viewer is not None
    try:
        root.update()
        assert root.focus_get().winfo_toplevel() is viewer
        root.focus_get().event_generate(tv.shortcuts.bind_sequences("s")[0])
        assert saved == [viewer]
        root.focus_get().event_generate(tv.shortcuts.bind_sequences("f")[0])
        root.update()
        dialog = viewer._find_dialog
        assert dialog is not None
        entry = root.focus_get()
        assert str(entry.cget("textvariable")) == str(dialog.find_var)
        entry.event_generate("<Escape>")
        root.update()
        assert not dialog.winfo_exists()
    finally:
        _close(viewer)


def test_keyboard_focus_lost_before_reopen(root, tmp_path, monkeypatch):
    path = _write_outputs(tmp_path, ["json"])
    viewer = _open(root, path)
    try:
        monkeypatch.setattr(viewer, "focus_displayof", lambda: None)
        forced = []
        monkeypatch.setattr(viewer, "focus_force", lambda: forced.append(True))
        monkeypatch.setattr(viewer, "lift", lambda: forced.append(True))
        monkeypatch.setattr(viewer, "deiconify", lambda: forced.append(True))
        assert tv.open_viewer(root, path) is viewer
        root.update()
        assert not forced
    finally:
        _close(viewer)


def test_keyboard_focus_lost_while_mapping(root, monkeypatch):
    window = tk.Toplevel(root)
    focused = []
    monkeypatch.setattr(window, "focus_displayof", lambda: root)
    monkeypatch.setattr(window, "winfo_viewable", lambda: True)
    monkeypatch.setattr(window, "focus_set", lambda: focused.append(True))
    tv._focus_on_open(window, window)
    monkeypatch.setattr(window, "focus_displayof", lambda: None)
    root.update()
    assert not focused


def test_automatic_viewer_never_requests_focus(root, tmp_path, monkeypatch):
    path = _write_outputs(tmp_path, ["json"])
    root.deiconify()
    root.update()
    root.focus_force()
    root.update()
    requests = []
    monkeypatch.setattr(tv, "_focus_on_open", lambda *args: requests.append(args))
    viewer = tv.open_viewer(root, path, activate=False)
    try:
        assert tv.open_viewer(root, path, activate=False) is viewer
        root.update()
        assert root.focus_get() is root
        assert not requests
    finally:
        _close(viewer)


def test_aqua_focus_uses_native_activation(root, monkeypatch):
    from app import desktop_alert

    window = tk.Toplevel(root)
    monkeypatch.setattr(tv.mac_native, "is_aqua", lambda w: True)
    monkeypatch.setattr(window, "focus_displayof", lambda: root)
    raised = []
    monkeypatch.setattr(window, "lift", lambda: raised.append(True))
    monkeypatch.setattr(desktop_alert, "window_has_focus", lambda w: False)
    tv._focus_on_open(window, window)
    assert not raised
    monkeypatch.setattr(window, "focus_displayof", lambda: None)
    monkeypatch.setattr(desktop_alert, "window_has_focus", lambda w: True)
    tv._focus_on_open(window, window)
    assert raised


@pytest.mark.parametrize("change", ["selection", "filter", "reading", "edited", "deleted"])
def test_stale_replace_reveals_before_edit(root, tmp_path, change):
    viewer, dlg = _dialog(root, tmp_path, ["می‌رود north", "می‌رود 中文"])
    try:
        dlg.find_var.set("می‌رود")
        dlg.replace_var.set("رفت")
        assert dlg.find_next()
        if change == "deleted":
            assert dlg.find_next()
            viewer._apply_edit(viewer.segments[:1], "delete")
            dlg.replace_current()
            assert viewer.segments[0]["text"] == "می‌رود north"
            assert viewer.tree.selection() == ("0",)
            return
        if change == "filter":
            viewer.search_var.set("中文")
        elif change == "reading":
            viewer._reading_enabled.set(True)
            viewer._toggle_reading()
        elif change == "edited":
            viewer._apply_cue_text(0, "می‌رود south", "edit")
            viewer.tree.selection_set("0")
        else:
            viewer.tree.selection_set("1")
        before = [s["text"] for s in viewer.segments]
        dlg.replace_current()
        assert [s["text"] for s in viewer.segments] == before
        assert viewer.tree.selection() == ("1",)
        dlg.replace_current()
        assert [s["text"] for s in viewer.segments] == [before[0], "رفت 中文"]
    finally:
        dlg.destroy()
        _close(viewer)


def test_changed_search_result(root, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.dialogs.search_dialog import SearchDialog
    from core.search import SearchHit

    path = tmp_path / "中文.json"
    rows = [dict(text=t, start=i, end=i+1) for i, t in enumerate(["می‌رود", "other"])]
    path.write_text(json.dumps(rows), encoding="utf8")
    hits = [SearchHit(str(path), 1, "می‌رود", 1., 1.)]
    dialog = SimpleNamespace(tree=SimpleNamespace(focus=lambda: "0"), _hits=hits, _master_window=root)
    warnings = []
    seeks = []
    monkeypatch.setattr(tv.TranscriptViewer, "_seek_to", lambda self, seconds: seeks.append(seconds))
    monkeypatch.setattr(tv, "notify", lambda *a: warnings.append(a))
    SearchDialog._open_selected(dialog)
    viewer = tv._OPEN_VIEWERS[tv._viewer_key(str(path))]
    try:
        assert viewer.tree.selection() == ("0",)
        assert seeks == [0.] and not warnings
        hits[0] = SearchHit(str(path), 0, "other", 1.)
        SearchDialog._open_selected(dialog)
        assert viewer.tree.selection() == ("1",)
        hits[0] = SearchHit(str(path), 0, "gone", 1.)
        SearchDialog._open_selected(dialog)
        assert warnings[-1][2] == "warning"
        assert viewer.tree.selection() == ("1",)
        assert seeks == [0., 1.]
        viewer._apply_cue_text(1, "می‌رود", "edit")
        hits[0] = SearchHit(str(path), 2, "می‌رود", 1., 2.)
        warnings.clear()
        SearchDialog._open_selected(dialog)
        assert warnings[-1][2] == "warning"
    finally:
        _close(viewer)


def test_passage_checks_every_line_and_time(notices):
    from types import SimpleNamespace
    from core.search import SearchHit

    viewer = SimpleNamespace(segments=[dict(text=t, start=i) for i, t in
                                      enumerate(["中文", "old", "中文", "ใหม่"])])
    hit = SearchHit("a.json", 0, "中文 ใหม่", 1., passage=True, passage_lines=("中文", "ใหม่"))
    assert tv._locate_hit(viewer, hit) == (2., 2)
    hit = SearchHit("a.json", 0, "中文", 1.)
    assert tv._locate_hit(viewer, hit) == (0., 0)
    assert not notices
    hit.start_seconds = 3.
    assert tv._locate_hit(viewer, hit) == (None, None)
    assert notices[-1][1] == "warning"


def test_quality_word_reload(root, tmp_path, monkeypatch):
    path = tmp_path / "words.json"
    rows = _segments()
    rows[1]["words"] = [dict(word=w, start=2, end=2) for w in rows[1]["text"].split()]
    path.write_text(json.dumps(rows), encoding="utf8")
    for _ in range(2):
        viewer = _open(root, str(path))
        viewer._refresh_quality()
        issue, = [i for i in viewer._qc_issues if i.code == "instant_words"]
        assert issue.index == 1 and tv._quality_message(issue)
        monkeypatch.setattr(viewer, "_seek_to", lambda *_: None)
        viewer._qc_tree.selection_set(str(viewer._qc_issues.index(issue)))
        viewer._on_qc_select(None)
        assert viewer.tree.selection() == ("1",)
        _close(viewer)


def test_spelling_clock():
    from types import SimpleNamespace
    from core.writers.base import karaoke_tokens

    words = [dict(word=" " + w, start=i, end=i+1, probability=.8, confidence=1, tokens=[2])
             for i, w in enumerate("Lan می‌رود Hà".split())]
    cue = dict(start=0, end=3, text="Lan می‌رود Hà", words=words)
    def change(text, **fields):
        obj = SimpleNamespace(segments=[dict(cue, **fields)], _apply_edit=lambda rows, _: rows[0])
        return tv.TranscriptViewer._apply_cue_text(obj, 0, text, "edit")
    for i, text in enumerate(("Lân می‌رود Hà", "Lan می‌آید Hà", "Lan می‌رود Hải")):
        row = change(text)
        assert row["words"][i] == dict(word=" " + text.split()[i], start=i, end=i+1)
        assert row["words"][i-1] is words[i-1] and karaoke_tokens(row)
        assert words[i]["probability"] == .8
    for text in ("Lan Hà", "Lan Hà می‌رود", "Lan Lan Hà", "Lan ! Hà",
                 "Lan می‌رود Hà Mai", "Lan\nمی‌آید Hà", "Lan ภา ษา Hà"):
        assert "words" not in change(text)
    for fields in (dict(translation="a"), dict(recognized_text="b"),
                   dict(words=[dict(words[0], end=2), *words[1:]])):
        assert "words" not in change("Lân می‌رود Hà", **fields)


def test_spelling_history(root, tmp_path, notices):
    path = tmp_path / "names.json"
    cue = dict(start=0, end=2, text="My name",
               words=[dict(word=w, start=i, end=i+1) for i, w in enumerate(["My", "name"])])
    path.write_text(json.dumps([cue]), encoding="utf8")
    viewer = _open(root, str(path))
    _edit_first_segment(viewer, "My Name")
    viewer._undo_edit()
    assert viewer.segments[0]["words"] == cue["words"]
    viewer._redo_edit()
    viewer._save_changes()
    viewer._finish_exports()
    _close(viewer)
    viewer = _open(root, str(path))
    from core.writers.vtt import _karaoke_payload
    assert viewer.segments[0]["words"][1]["word"] == "Name"
    assert "<00:00:01.000><c>Name</c>" in _karaoke_payload(viewer.segments[0])
    _close(viewer)


def test_loop_language_snapshot(root, tmp_path):
    path = tmp_path / "repeat.json"
    rows = [dict(start=i, end=i+1, text="yes " * 6, language="en") for i in range(2)]
    path.write_text(json.dumps(rows), encoding="utf8")
    viewer = _open(root, str(path))
    viewer._refresh_quality()
    assert any(i.code == "cross_cue_loop" for i in viewer._qc_issues)
    viewer.segments[1]["language"] = "vi"
    viewer._refresh_quality()
    assert not any(i.code == "cross_cue_loop" for i in viewer._qc_issues)
    _close(viewer)


def test_extend_fast_cues(root, tmp_path, monkeypatch, notices):
    path = tmp_path / "fast.json"
    rows = [dict(start=0, end=.7, text="hi"), dict(start=2, end=3, text="last")]
    path.write_text(json.dumps(rows), encoding="utf8")
    viewer = _open(root, str(path))
    def stale(*args, **kwargs):
        viewer.segments = viewer.segments.copy()
        return True
    for answer in (lambda *a, **k: False, stale):
        monkeypatch.setattr(tv.messagebox, "askyesno", answer)
        viewer._extend_fast_cues()
        assert viewer.segments == rows
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **k: True)
    viewer._extend_fast_cues()
    viewer._extend_fast_cues()
    assert viewer.segments[0]["end"] == .833
    viewer._undo_edit()
    assert viewer.segments == rows
    viewer._redo_edit()
    viewer._save_changes()
    viewer._finish_exports()
    _close(viewer)
    viewer = _open(root, str(path))
    assert viewer.segments[0]["end"] == .833
    _close(viewer)


def test_wrapped_word_warning():
    from types import SimpleNamespace
    cue = dict(start=0, end=2, text="你好\n世界朋友", unspaced_break=dict(offset=2, edge="好世"),
               words=[dict(word=w, start=1, end=1) for w in ("你好世", "界", "朋友")])
    viewer = SimpleNamespace(segments=[cue], language="zh", _qc_tree=None, _qc_profiles={"a": "zh"},
                             _qc_language_var=SimpleNamespace(get=lambda: "a"),
                             _qc_snapshot=None)
    class Captured(Exception):
        pass
    def capture(*args, **kwargs):
        raise Captured()
    viewer._qc_limits_var = SimpleNamespace(set=capture)
    with pytest.raises(Captured):
        tv.TranscriptViewer._refresh_quality(viewer)
    assert any(i.code == "instant_words" for i in tv.subtitle_qc.check_segments(viewer._qc_snapshot[1]))


@pytest.mark.parametrize("system, pressed, foreign", [
    ("win32", 0x40000, (4, 0x20000)), ("darwin", 32 | 64, (4, 8, 16)), ("linux", 0, (4, 8, 64))])
def test_a_pressed_arrow_key_changes_the_time(root, tmp_path, monkeypatch, system, pressed, foreign):
    """The system marks every arrow key it reports; event_generate() alone does not."""
    path = tmp_path / "a.json"
    path.write_text(json.dumps([dict(start=9.9, end=12, text="a")]), encoding="utf-8")
    v = _open(root, str(path))
    d = tv.EditTimestampDialog(v, 0)
    monkeypatch.setattr(tv.viewer_ear, "composing", lambda _w: False)
    monkeypatch.setattr(tv.sys, "platform", system)

    def press(key, state):
        d._adjust(SimpleNamespace(widget=d._start_entry, keysym=key, state=pressed | state))
        return d.start_var.get()

    assert press("Up", 0) == "00:00:10.000"
    assert press("Down", 1) == "00:00:09.000"
    for state in foreign:
        assert press("Up", state) == "00:00:09.000"
    monkeypatch.undo()
    d.destroy()
    _close(v)


def test_timestamp_keys(root, tmp_path, notices):
    from pathlib import Path
    from core.convert import parse_to_segments
    from core.transcriber import _write_outputs as write

    rows = parse_to_segments(str(Path("site/example/color.srt")))
    rows[0]["text"] = "می‌خواهم 中文"
    rows[1]["words"] = [dict(start=6.56, end=7, word="Perhaps")]
    base = str(tmp_path / "درس")
    write(base, rows, "", ["json", "srt"])
    v = _open(root, base + ".json")
    root.deiconify()
    root.update()
    v.deiconify()
    v.update()
    before = v.segments
    d = tv.EditTimestampDialog(v, 0)
    d.update()
    start, end = [w for w in d.winfo_children()[0].winfo_children() if isinstance(w, tv.ttk.Entry)]
    d.deiconify()
    d.update()
    start.focus_force()
    d.update()
    if sys.platform == "win32" and d.focus_get() is None:
        pytest.skip("Windows gave the keyboard focus to no window of this process")
    assert d.focus_get() is start and start.bind("<Up>")
    start.selection_range(1, 4)
    for _ in range(100):
        start.event_generate("<Up>")
    assert start.get() == "00:00:10.000" and start.selection_present()
    d._save()
    assert d.error_var.get() and v.segments is before
    for state in (4, 0x20000, 0x20004, 16 if sys.platform == "darwin" else 64):
        start.event_generate("<Down>", state=state)
    assert start.get() == "00:00:10.000"
    start.event_generate("<<StartComposition>>")
    start.event_generate("<Down>")
    assert start.get() == "00:00:10.000"
    start.event_generate("<Escape>")
    assert d.winfo_exists()
    start.event_generate("<<EndComposition>>")
    d.start_var.set("bad")
    start.event_generate("<Down>")
    assert start.get() == "bad" and "valid time" in d.error_var.get()
    d.start_var.set("0.05")
    start.event_generate("<Down>")
    assert start.get() == "00:00:00.000"
    end.focus_force()
    d.update()
    d.end_var.set("59.950")
    end.selection_range(0, "end")
    end.event_generate("<Up>")
    assert end.index("sel.last") == 12
    assert end.get() == "00:01:00.050"
    d.end_var.set("59.950")
    end.selection_range(3, "end")
    end.event_generate("<Up>")
    assert end.index("sel.first") == 9 and end.index("sel.last") == 12
    end.event_generate("<Shift-Down>")
    assert end.get() == "00:00:59.050"
    end.event_generate("<Escape>")
    assert not d.winfo_exists() and v.segments is before
    stale = tv.EditTimestampDialog(v, 0)
    d = tv.EditTimestampDialog(v, 0)
    d.update()
    first = next(w for w in d.winfo_children()[0].winfo_children() if isinstance(w, tv.ttk.Entry))
    first.focus_force()
    d.update()
    first.event_generate("<Up>")
    d._save()
    assert v.segments[0]["start"] == .1 and v.segments[1] is before[1]
    edited = v.segments
    stale._save()
    assert stale.error_var.get() and v.segments is edited
    stale.destroy()
    v._undo_edit()
    assert v.segments is before
    v._redo_edit()
    v._save_changes()
    v._finish_exports()
    _close(v)
    assert parse_to_segments(base + ".srt")[0]["start"] == .1
    v = _open(root, base + ".json")
    assert v.segments == edited and v.segments[1:] == before[1:]
    _close(v)


def test_timestamp_numlock(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    dialog = MagicMock()
    dialog._composing.return_value = False
    entry = MagicMock()
    entry.get.return_value = "59.950"
    entry.index.return_value = 6
    event = SimpleNamespace(widget=entry, state=9, keysym="Up")
    monkeypatch.setattr(tv, "sys", SimpleNamespace(platform="win32"))
    assert tv.EditTimestampDialog._adjust(dialog, event) == "break"
    entry.icursor.assert_called_once_with("end")
    event.state = 0x20000
    assert tv.EditTimestampDialog._adjust(dialog, event) is None
