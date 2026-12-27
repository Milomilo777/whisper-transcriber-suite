"""Headless smoke for the transcript search dialog.

Mirrors tests/core/test_transcript_viewer.py's pattern: a real,
withdrawn tk.Tk() root plus the actual SearchDialog class, no VLC/
model dependency. Background work (reindex, search) is monkeypatched
out at the core.search boundary so these stay hermetic and fast.
"""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")


def _search_with_callbacks(monkeypatch):
    from unittest.mock import Mock
    from app.dialogs.search_dialog import SearchDialog

    callbacks = []
    dialog = SearchDialog.__new__(SearchDialog)
    dialog._search_seq = 1
    dialog._worker_timers = set()
    dialog._can_update = lambda: True
    dialog._reindex_btn = Mock()
    dialog.status_var = Mock()
    dialog.query_var = Mock()
    dialog.tree = Mock()
    dialog.tree.get_children.return_value = ("0",)
    dialog._hits = [object()]
    dialog.master = Mock(post_to_main=callbacks.append)
    dialog.after = lambda delay, callback: callbacks.append(callback)
    monkeypatch.setattr("core._threads.safe_thread", lambda target, name: target())
    return dialog, callbacks


def test_search_reports_finished_transcripts_without_json(monkeypatch, tmp_path):
    from core import history, search

    monkeypatch.setattr(history, "default_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    saved = tmp_path / "talk.JSON"
    saved.write_text('[{"start":0,"end":1,"text":"hello"}]', encoding="utf-8")
    missing = tmp_path / "moved.json"
    with history.HistoryDB() as db:
        for status, paths in [
            ("finished", ["first.srt", "first.txt"]),
            ("finished", [str(missing)]),
            ("finished", ["talk.pdf", str(saved)]),
            ("failed", ["partial.txt"]),
        ]:
            db.finish_transcription(db.insert_transcription(paths[0]), status, paths)
        db.insert_transcription("pending.wav")

    dialog, callbacks = _search_with_callbacks(monkeypatch)
    dialog.query_var.get.return_value = "absent"
    monkeypatch.setattr("app.dialogs.search_dialog.script_fonts.tree_row_tags", lambda *_a: ())

    def refresh():
        dialog._reindex()
        while callbacks:
            callbacks.pop(0)()
        return dialog.status_var.set.call_args.args[0]

    assert refresh() == "0 results · 2 skipped (no JSON)"
    dialog.query_var.get.return_value = "hello"
    assert refresh() == "1 result · 2 skipped (no JSON)"
    missing.write_bytes(saved.read_bytes())
    dialog.query_var.get.return_value = ""
    assert refresh() == "1 skipped (no JSON)"
    dialog._run_search()
    dialog.status_var.set.assert_called_with("1 skipped (no JSON)")
    with history.HistoryDB() as db:
        with db._txn() as conn:
            conn.execute("DELETE FROM transcriptions WHERE file_path='first.srt'")
    assert refresh() == ""


def test_failed_reindex_survives_pending_query(monkeypatch):
    from unittest.mock import Mock

    dialog, callbacks = _search_with_callbacks(monkeypatch)
    dialog.query_var.get.return_value = "old query"
    monkeypatch.setattr("core.search.reindex_all_history", Mock(side_effect=OSError("locked")))
    search = Mock(return_value=[])
    monkeypatch.setattr("core.search.search", search)
    dialog._reindex()
    callbacks.pop(0)()
    dialog._finish_search([], None, 1)
    assert "locked" in dialog.status_var.set.call_args.args[0]
    assert dialog._hits == []
    dialog.tree.delete.assert_called_once_with("0")
    search.assert_not_called()
    assert not dialog._reindexing


def test_busy_main_queue_cannot_lose_search_completions(monkeypatch):
    dialog, callbacks = _search_with_callbacks(monkeypatch)
    dialog.master.post_to_main = lambda fn: None
    dialog.query_var.get.return_value = "hello"
    monkeypatch.setattr("core.search.reindex_all_history", lambda *, stats: 1)
    monkeypatch.setattr("core.search.search", lambda query, limit, passages: [])
    dialog._reindex()
    callbacks.pop(0)()
    dialog._reindex_btn.state.assert_called_with(["!disabled"])
    assert not dialog._reindexing
    callbacks.pop(0)()
    dialog.status_var.set.assert_called_with("0 results")
    assert not callbacks


@pytest.mark.parametrize("first", ["timer", "post"])
def test_search_completion_posts_promptly_and_runs_once(monkeypatch, first):
    dialog, timers = _search_with_callbacks(monkeypatch)
    posted = []
    dialog.master.post_to_main = posted.append
    dialog.query_var.get.return_value = ""
    monkeypatch.setattr("core.search.reindex_all_history", lambda *, stats: 1)
    dialog._reindex()
    assert len(posted) == len(timers) == 1
    primary, late = (timers, posted) if first == "timer" else (posted, timers)
    primary.pop()()
    assert not dialog._reindexing
    dialog._reindex_btn.state.reset_mock()
    late.pop()()
    dialog._reindex_btn.state.assert_not_called()
    assert not timers


def test_search_launch_failure_allows_retry(monkeypatch):
    from unittest.mock import Mock

    dialog, callbacks = _search_with_callbacks(monkeypatch)
    monkeypatch.setattr("core._threads.safe_thread", Mock(side_effect=RuntimeError("no threads")))
    dialog._reindex()
    assert not dialog._reindexing
    assert "no threads" in dialog.status_var.set.call_args.args[0]
    assert not callbacks


def test_search_destroy_cancels_pending_result_timers(monkeypatch):
    from app.dialogs.search_dialog import SearchDialog

    monkeypatch.setattr("core._threads.safe_thread", lambda *args, **kwargs: None)
    root = tk.Tk()
    root.withdraw()
    try:
        dialog = SearchDialog(root)
        dialog.query_var.set("draft")
        dialog._run_search()
        pending = set(dialog._worker_timers)
        assert len(pending) == 2
        dialog.destroy()
        assert pending.isdisjoint(root.tk.call("after", "info"))
    finally:
        root.destroy()


def test_dialog_builds_and_starts_indexing(monkeypatch):
    import app.dialogs.search_dialog as sd

    # __init__ kicks off a REAL background thread (core._threads.safe_thread)
    # that would otherwise touch the actual machine's history.db / search.db.
    # Stub the one call it makes into core.search so this stays hermetic —
    # patching at that boundary (not "safe_thread", which search_dialog only
    # ever imports inside the worker closure, never as a module attribute).
    monkeypatch.setattr("core.search.reindex_all_history", lambda *, stats: 0)
    # Never start the real worker thread either: with a bare Tk root (no
    # post_to_main) it falls back to self.after() from a non-main thread,
    # which can outlive root.destroy() and abort the interpreter when Tcl
    # objects are garbage-collected off the main thread (seen on CI as
    # "Fatal Python error: Aborted" in a later, unrelated test).
    monkeypatch.setattr("core._threads.safe_thread", lambda target, name=None: None)

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog(root)
        dialog.withdraw()
        try:
            # Checked immediately after construction, before the background
            # thread's post_to_main callback could possibly have run (nothing
            # pumps the Tk event loop in this headless test) — so this is the
            # real, deterministic "just opened" state regardless of what the
            # stubbed reindex does.
            assert dialog.status_var.get() == "Indexing…"
            assert dialog.tree.get_children() == ()
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_finish_search_populates_tree_rows():
    import app.dialogs.search_dialog as sd
    from core.search import SearchHit

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)  # skip __init__'s reindex kickoff
        tk.Toplevel.__init__(dialog, root)
        dialog._build_widgets()
        dialog._closing = False
        dialog._search_seq = 0
        dialog.withdraw()
        try:
            hits = [
                SearchHit(json_path="C:/x/demo.json", segment_index=0,
                          text="hello world", score=0.9, start_seconds=12.0),
                SearchHit(json_path="C:/x/other.json", segment_index=3,
                          text="second hit", score=0.5, start_seconds=75.0),
            ]
            dialog._finish_search(hits, None, 0)
            rows = dialog.tree.get_children()
            assert len(rows) == 2
            assert dialog.tree.item(rows[0], "values") == ("demo.json", "00:00:12", "hello world")
            assert dialog.tree.item(rows[1], "values") == ("other.json", "00:01:15", "second hit")
            assert dialog.status_var.get() == "2 results"
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_finish_search_reports_error():
    import app.dialogs.search_dialog as sd

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._build_widgets()
        dialog._closing = False
        dialog._search_seq = 0
        dialog.withdraw()
        try:
            dialog._finish_search([], "search.db is locked", 0)
            assert "search.db is locked" in dialog.status_var.get()
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_open_selected_opens_viewer_at_result_time(monkeypatch, tmp_path):
    import app.dialogs.search_dialog as sd
    from core.search import SearchHit

    json_path = tmp_path / "demo.json"
    json_path.write_text("[]", encoding="utf-8")

    opened: dict = {}

    def fake_open_viewer(master, path, initial_seek_seconds=None, **kwargs):
        opened["master"] = master
        opened["path"] = path
        opened["seek"] = initial_seek_seconds
        opened["index"] = kwargs["initial_segment_index"]

    monkeypatch.setattr(
        "app.dialogs.transcript_viewer.open_viewer", fake_open_viewer,
    )

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._master_window = root
        dialog._build_widgets()
        dialog._closing = False
        dialog._search_seq = 0
        dialog.withdraw()
        try:
            hit = SearchHit(
                json_path=str(json_path), segment_index=0,
                text="hello", score=1.0, start_seconds=42.0,
            )
            dialog._finish_search([hit], None, 0)
            dialog.tree.selection_set("0")
            dialog.tree.focus("0")
            dialog._open_selected()
            assert opened["path"] == str(json_path)
            assert opened["seek"] == 42.0
            assert opened["index"] == 0
        finally:
            dialog._on_close()
    finally:
        root.destroy()


# ---------- 2026-08-16 Codex second-opinion findings, verified + fixed -----


def test_finish_search_discards_stale_out_of_order_result():
    """A slow older search's result landing AFTER a newer one must not
    clobber the newer, already-displayed results (Codex finding #2)."""
    import app.dialogs.search_dialog as sd
    from core.search import SearchHit

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._build_widgets()
        dialog._closing = False
        dialog._search_seq = 2  # a newer search (seq 2) already started
        dialog.withdraw()
        try:
            newer_hit = SearchHit(json_path="C:/x/new.json", segment_index=0,
                                   text="newer result", score=1.0, start_seconds=1.0)
            dialog._finish_search([newer_hit], None, 2)  # newer search lands first
            older_hit = SearchHit(json_path="C:/x/old.json", segment_index=0,
                                   text="stale result", score=1.0, start_seconds=1.0)
            dialog._finish_search([older_hit], None, 1)  # older (seq 1) lands late
            rows = dialog.tree.get_children()
            assert len(rows) == 1
            assert dialog.tree.item(rows[0], "values")[0] == "new.json"
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_run_search_increments_sequence_per_call(monkeypatch):
    import app.dialogs.search_dialog as sd

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._build_widgets()
        dialog._closing = False
        dialog._search_seq = 0
        dialog.withdraw()
        try:
            monkeypatch.setattr(
                "core._threads.safe_thread", lambda target, name=None: None,
            )
            dialog.query_var.set("first query")
            dialog._run_search()
            assert dialog._search_seq == 1
            dialog.query_var.set("second query")
            dialog._run_search()
            assert dialog._search_seq == 2
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_empty_submission_clears_pending_search(monkeypatch):
    from app.dialogs.search_dialog import SearchDialog
    from core.search import SearchHit

    monkeypatch.setattr("core._threads.safe_thread", lambda target, name=None: None)
    root = tk.Tk()
    root.withdraw()
    try:
        dialog = SearchDialog(root)
        dialog.withdraw()
        dialog.query_var.set("old query")
        dialog._run_search()
        pending = dialog._search_seq
        dialog.query_var.set(" ")
        dialog._run_search()
        hit = SearchHit("old.json", 0, "stale", 1.0, 0.0)
        dialog._finish_search([hit], None, pending)
        assert dialog.tree.get_children() == ()
        assert dialog.status_var.get() == ""
    finally:
        root.destroy()


@pytest.mark.parametrize("callback", ["search", "reindex"])
def test_completion_after_parent_destruction_is_ignored(monkeypatch, callback):
    from app.dialogs.search_dialog import SearchDialog
    from core.search import SearchHit

    monkeypatch.setattr("core._threads.safe_thread", lambda target, name=None: None)
    root = tk.Tk()
    root.withdraw()
    try:
        parent = tk.Toplevel(root)
        parent.withdraw()
        dialog = SearchDialog(parent)
        dialog.withdraw()
        parent.destroy()
        if callback == "search":
            hit = SearchHit("old.json", 0, "stale", 1.0, 0.0)
            dialog._finish_search([hit], None, dialog._search_seq)
        else:
            dialog._finish_reindex("indexed")
    finally:
        root.destroy()


def test_escape_routes_through_the_real_on_close(monkeypatch):
    """Escape used to call self.destroy() directly, bypassing the
    _closing flag _on_close sets -- a background reindex/search
    callback landing after that could still touch dead widgets
    (Codex finding #1). Goes through the REAL __init__ binding (not a
    hand-rolled rebind) so this actually exercises the fix."""
    import app.dialogs.search_dialog as sd

    monkeypatch.setattr("core.search.reindex_all_history", lambda *, stats: 0)
    # Never start the real worker thread either: with a bare Tk root (no
    # post_to_main) it falls back to self.after() from a non-main thread,
    # which can outlive root.destroy() and abort the interpreter when Tcl
    # objects are garbage-collected off the main thread (seen on CI as
    # "Fatal Python error: Aborted" in a later, unrelated test).
    monkeypatch.setattr("core._threads.safe_thread", lambda target, name=None: None)

    root = tk.Tk()
    root.deiconify()
    try:
        dialog = sd.SearchDialog(root)
        # A withdrawn/never-mapped window does not reliably dispatch a
        # synthetic keyboard event through its bindings (confirmed via a
        # real-window driver script during this session — the same
        # mapped-window requirement <<Button-1>> click dispatch needs).
        dialog.deiconify()
        dialog.lift()
        dialog.focus_force()
        dialog.update_idletasks()
        dialog.update()
        assert dialog._closing is False
        dialog.event_generate("<Escape>")
        dialog.update()
        assert dialog._closing is True
    finally:
        root.destroy()


def test_open_selected_with_no_selection_is_a_noop():
    import app.dialogs.search_dialog as sd

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._master_window = root
        dialog._build_widgets()
        dialog._closing = False
        dialog.withdraw()
        try:
            dialog._open_selected()  # must not raise
        finally:
            dialog._on_close()
    finally:
        root.destroy()


def test_reindex_is_single_flight_and_button_follows(monkeypatch):
    import app.dialogs.search_dialog as sd

    started = []
    monkeypatch.setattr(
        "core._threads.safe_thread",
        lambda target, name=None: started.append(name),
    )

    root = tk.Tk()
    root.withdraw()
    try:
        dialog = sd.SearchDialog.__new__(sd.SearchDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog._build_widgets()
        dialog._closing = False
        dialog.withdraw()
        try:
            dialog._reindex()
            dialog._reindex()  # second click while the first pass runs
            assert started == ["search-reindex"]
            assert dialog._reindex_btn.instate(["disabled"])
            dialog._finish_reindex("done")
            assert not dialog._reindex_btn.instate(["disabled"])
            dialog._reindex()
            assert started == ["search-reindex", "search-reindex"]
        finally:
            dialog._on_close()
    finally:
        root.destroy()


@pytest.mark.parametrize("found, rows, line", [(100, 100, "100 results"), (101, 100, "100+ results"), (3, 3, "3 results")])
def test_a_cut_list_says_that_there_is_more(monkeypatch, found, rows, line):
    from types import SimpleNamespace

    dialog, callbacks = _search_with_callbacks(monkeypatch)
    dialog.query_var.get.return_value = "hello"
    hits = [SimpleNamespace(json_path=f"C:/t/{n}.json", start_seconds=n, text="hello", segment_index=n)
            for n in range(found)]
    monkeypatch.setattr("core.search.search", lambda query, limit, passages: hits[:limit] if passages else [])
    monkeypatch.setattr("app.dialogs.search_dialog.script_fonts.tree_row_tags", lambda *_a: ())
    dialog._run_search()
    callbacks.pop(0)()
    dialog.status_var.set.assert_called_with(line)
    assert len(dialog._hits) == dialog.tree.insert.call_count == rows


def test_partial_matches_are_identified(monkeypatch):
    from core.search import SearchHit

    dialog, _ = _search_with_callbacks(monkeypatch)
    dialog.query_var.get.return_value = "where was the bridge closed?"
    monkeypatch.setattr("app.dialogs.search_dialog.script_fonts.tree_row_tags", lambda *_a: ())
    dialog._finish_search([SearchHit("file.json", 12, "bridge closed", 2.0, passage=True)], None, 1)
    assert "Passages matching some words" in dialog.tree.heading.call_args.kwargs["text"]
    dialog._finish_search([SearchHit("file.json", 12, "bridge closed", 1.0)], None, 1)
    assert dialog.tree.heading.call_args.kwargs["text"] == "Match"


def test_the_mark_of_a_cut_list_is_there_in_every_language():
    import json
    from pathlib import Path

    from app import i18n

    for path in sorted((Path(i18n.__file__).parent / "locales").glob("*.json")):
        forms = json.loads(path.read_text(encoding="utf-8"))["messages"]["{n} result"]
        form = forms[i18n.PLURAL_RULES[i18n.LANGUAGES_BY_CODE[path.stem].plural][1](100)]
        assert "{n}" in form, path.name
