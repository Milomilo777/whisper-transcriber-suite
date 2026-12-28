"""The "Save shareable page" question window and save flow, on a real (hidden) Tk root."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.dialogs import share_page as sp


@pytest.mark.parametrize("mode", ["embedded", "none"])
def test_sound_dialog_uses_public_name_for_title(tmp_path, monkeypatch, mode):
    media = tmp_path / "private.wav"
    media.touch()
    out = tmp_path / "public.html"
    monkeypatch.setattr(sp, "ask_options", lambda *a, **k: ("save", False, True))
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **k: str(out))
    monkeypatch.setattr(sp, "notify", lambda *a: None)
    monkeypatch.setattr(sp, "_save_with_sound", lambda master, save: save(audio=mode))
    monkeypatch.setattr(sp.html_transcript, "write_page", lambda *a, **k: seen.append(k) or str(out))
    seen = []
    assert sp.save_shareable_page(None, segments=[{"text": "می‌روم"}], media_path=str(media),
                                  json_path=str(tmp_path / "client.json")) == str(out)
    assert seen[0]["title"] == "public"


@pytest.mark.parametrize("linked", [False, True])
def test_unembedded_page_uses_chosen_title_and_heading(tmp_path, monkeypatch, linked):
    media = tmp_path / "talk.mp3"
    if linked:
        media.touch()
    out = tmp_path / "می‌روم & 分享.v2.html"
    monkeypatch.setattr(sp, "ask_options", lambda *a, **k: ("save", False, False))
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **k: str(out))
    assert sp.save_shareable_page(None, segments=SEGS, media_path=str(media) if linked else None,
                                  json_path=str(tmp_path / "private-client.json")) == str(out)
    page = out.read_text(encoding="utf-8")
    assert "<title>می‌روم &amp; 分享.v2</title>" in page
    assert '<h1 dir="rtl">می‌روم &amp; 分享.v2</h1>' in page
    assert "private-client" not in page
    assert ('src="talk.mp3"' in page) == linked


@pytest.mark.parametrize("present", [True, False])
def test_card_shares_only_managed_repair(tmp_path, monkeypatch, present):
    from app.app import App
    from core import _checkpoint

    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    repair = tmp_path / "repaired-audio-1-abcdefgh.wav"
    if present:
        repair.touch()
    transcript = tmp_path / "test.json"
    transcript.write_text(json.dumps([{"text": "test", "audio_repaired": True}]), encoding="utf-8")
    seen = []
    monkeypatch.setattr(sp, "save_shareable_page", lambda *a, **kw: seen.append(kw))
    App._save_shareable_page_for(SimpleNamespace(), "original.mka", str(transcript),
                                 task=SimpleNamespace(repair_name=repair.name))
    assert seen[0]["media_path"] == (str(repair) if present else None)
    assert seen[0]["original_media"] == "original.mka"


def test_repair_export_protects_original_media(tmp_path, monkeypatch):
    original = tmp_path / "原声.mka"
    original.write_bytes(b"original")
    repair = tmp_path / "copy.wav"
    repair.touch()
    errors = []
    monkeypatch.setattr(sp, "ask_options", lambda *a, **k: ("save", False))
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **k: str(original))
    monkeypatch.setattr(sp.messagebox, "showerror", lambda *a, **k: errors.append(a))
    assert sp.save_shareable_page(None, segments=[{"text": "test"}], media_path=str(repair),
                                  original_media=str(original), json_path=str(tmp_path / "test.json")) is None
    assert original.read_bytes() == b"original" and len(errors) == 1


@pytest.fixture
def tk_root():
    tk = pytest.importorskip("tkinter")
    root = tk.Tk()
    root.withdraw()
    try:
        yield root
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass


def _widgets(widget):
    for child in widget.winfo_children():
        yield child
        yield from _widgets(child)


def _act(root, button_text: str | None, *, untick_footer: bool = False, linked: bool = False,
         seen: list | None = None):
    from tkinter import ttk

    def act() -> None:
        dialogs = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]
        assert len(dialogs) == 1
        dialog = dialogs[0]
        if linked:
            tick = next(w for w in _widgets(dialog) if isinstance(w, ttk.Checkbutton)
                        and "Include sound" in str(w.cget("text")))
            if tick.instate(["selected"]):
                tick.invoke()
        if seen is not None:
            seen.extend(str(w.cget("text")) for w in _widgets(dialog) if isinstance(w, ttk.Label))
        if untick_footer:
            next(w for w in _widgets(dialog) if isinstance(w, ttk.Checkbutton)).invoke()
        if button_text is None:
            dialog.destroy()
            return
        next(w for w in _widgets(dialog)
             if isinstance(w, ttk.Button) and str(w.cget("text")) == button_text).invoke()

    root.after(50, act)


SEGS = [{"start": 0.0, "end": 1.0, "text": "hello world", "speaker": "Speaker 1"}]


def test_save_writes_the_page_with_the_footer(tk_root, tmp_path, monkeypatch):
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x")
    out = tmp_path / "talk.html"
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: str(out))
    opened: list[str] = []
    monkeypatch.setattr(sp, "open_in_browser", lambda path, master: opened.append(path))
    seen: list[str] = []
    _act(tk_root, "Save\u2026", linked=True, seen=seen)
    path = sp.save_shareable_page(tk_root, segments=SEGS, media_path=str(media),
                                  json_path=str(tmp_path / "talk.json"), language="en")
    assert path == str(out)
    page = out.read_text(encoding="utf-8")
    assert 'src="talk.mp3"' in page and "made with Whisper Transcriber Suite" in page
    assert '<html lang="en">' in page
    assert opened == []
    note = " ".join(seen)
    assert "full transcript text" in note and "talk.mp3" in note


def test_save_and_open_without_footer(tk_root, tmp_path, monkeypatch):
    out = tmp_path / "t.html"
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: str(out))
    opened: list[str] = []
    monkeypatch.setattr(sp, "open_in_browser", lambda path, master: opened.append(path))
    _act(tk_root, "Save and open in browser", untick_footer=True)
    path = sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json"))
    assert path == str(out) and opened == [str(out)]
    page = out.read_text(encoding="utf-8")
    assert "Whisper Transcriber Suite" not in page
    assert "<audio" not in page


def test_cancel_and_closed_window_write_nothing(tk_root, tmp_path, monkeypatch):
    def never(**_k):
        raise AssertionError("no file dialog after Cancel")
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", never)
    _act(tk_root, "Cancel")
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json")) is None
    _act(tk_root, None)
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json")) is None
    assert list(tmp_path.iterdir()) == []


def test_cancelled_file_dialog_writes_nothing(tk_root, tmp_path, monkeypatch):
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: "")
    _act(tk_root, "Save\u2026")
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json")) is None
    assert list(tmp_path.iterdir()) == []


def test_empty_transcript_is_refused(tk_root, tmp_path, monkeypatch):
    shown: list[str] = []
    monkeypatch.setattr(sp.messagebox, "showinfo", lambda *a, **_k: shown.append(a[1]))
    assert sp.save_shareable_page(tk_root, segments=[{"text": "  "}], media_path=None,
                                  json_path=str(tmp_path / "t.json")) is None
    assert shown


def test_privacy_note_names_the_contents():
    note = sp.privacy_note("C:/x/My talk.mp4")
    assert "full transcript text" in note and "speaker" in note and "chapter" in note
    assert "My talk.mp4" in note and "together" in note
    assert "no player" in sp.privacy_note(None)


@pytest.mark.parametrize("seconds, ticked, disabled", [
    (2400, True, False), (3300, False, False), (38000, False, True),
])
def test_size_controls_the_default_and_the_limit(tk_root, seconds, ticked, disabled, monkeypatch):
    import threading
    from tkinter import ttk
    def probe(*args, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        return seconds

    monkeypatch.setattr(sp.page_audio, "recording_seconds", probe)

    seen = []

    def inspect():
        dialog = tk_root.winfo_children()[0]
        try:
            tick = next(w for w in _widgets(dialog) if isinstance(w, ttk.Checkbutton)
                        and "Include sound" in str(w.cget("text")))
            note = " ".join(str(w.cget("text")) for w in _widgets(dialog) if isinstance(w, ttk.Label))
            seen.extend(["MB" in str(tick.cget("text")), tick.instate(["selected"]),
                         tick.instate(["disabled"]), "whole recording" in note])
        finally:
            dialog.destroy()

    tk_root.after(200, inspect)
    sp.ask_options(tk_root, media_path="講座.wav", segments=[dict(SEGS[0], end=seconds)])
    assert seen == [True, ticked, disabled, ticked]


@pytest.mark.parametrize("seconds, spans", [(2400, [(0, 120)]), (6, [(0, 1)]), (10, [(0, 1)]),
                                            (6, [(5, 6)]), (6, [(0, 1), (2, 6)]), (6, [(0, 1), (1, 6, " ")])])
def test_immediate_duration_never_selects_sound_for_partial_transcript(tk_root, monkeypatch, seconds, spans):
    monkeypatch.setattr(sp.page_audio, "recording_seconds", lambda path: seconds)
    monkeypatch.setattr(sp, "threading", SimpleNamespace(Thread=lambda target, args, **kw:
                        SimpleNamespace(start=lambda: target(*args), is_alive=lambda: False)))
    segments = [dict(SEGS[0], start=s[0], end=s[1], text=s[2] if len(s) > 2 else "hello") for s in spans]
    seen = []
    _act(tk_root, "Save…", seen=seen)
    assert sp.ask_options(tk_root, media_path="talk.wav", segments=segments) == (sp.ACTION_SAVE, True, False)
    assert sp.privacy_note("talk.wav") in seen


@pytest.mark.parametrize("choice", ["pending", "linked", "embedded", "cancel"])
@pytest.mark.parametrize("end", [1, 6])
def test_late_duration_never_selects_sound_for_the_user(tk_root, monkeypatch, choice, end):
    from tkinter import ttk

    pending = True
    monkeypatch.setattr(sp.page_audio, "recording_seconds", lambda path: 6)
    monkeypatch.setattr(sp, "threading", SimpleNamespace(Thread=lambda target, args, **kw:
                        SimpleNamespace(start=lambda: target(*args), is_alive=lambda: pending)))
    seen = []

    def inspect():
        nonlocal pending
        dialog = tk_root.winfo_children()[0]
        buttons = {str(w.cget("text")): w for w in _widgets(dialog) if isinstance(w, ttk.Button)}
        tick = next(w for w in _widgets(dialog) if isinstance(w, ttk.Checkbutton))
        if pending:
            seen.append(tick.instate(["disabled", "!selected"]))
            if choice in ("pending", "cancel"):
                buttons["Save…" if choice == "pending" else "Cancel"].invoke()
                return
            pending = False
            tk_root.after(50, inspect)
            return
        if tick.instate(["disabled"]):
            tk_root.after(20, inspect)
            return
        seen.append(tick.instate(["!selected"]))
        if choice == "embedded":
            tick.invoke()
        expected = sp.privacy_note("talk.wav", choice == "embedded")
        seen.append(any(str(w.cget("text")) == expected for w in _widgets(dialog) if isinstance(w, ttk.Label)))
        buttons["Save and open in browser"].invoke()

    tk_root.after(20, inspect)
    timeout = tk_root.after(3000, lambda: tk_root.winfo_children()[0].destroy())
    result = sp.ask_options(tk_root, media_path="talk.wav", segments=[dict(SEGS[0], end=end)])
    tk_root.after_cancel(timeout)
    if choice in ("pending", "cancel"):
        assert seen == [True]
        assert result == ((sp.ACTION_SAVE, True, False) if choice == "pending" else None)
    else:
        assert seen == [True, True, True]
        assert result == (sp.ACTION_SAVE_OPEN, True, choice == "embedded")


def test_embedded_cancel_reaches_worker_without_waiting_on_tk(tk_root, tmp_path, monkeypatch):
    import threading
    from tkinter import ttk
    from core import burn_subs

    media = tmp_path / "می‌خوانم.mp3"
    media.write_bytes(b"stand-in")
    monkeypatch.setattr(sp.page_audio, "recording_seconds", lambda _: 10)
    started = threading.Event()
    seen = []

    def writer(*args, **kw):
        seen.extend([threading.current_thread() is not threading.main_thread(), kw["audio"]])
        kw["progress_cb"](50)
        started.set()
        assert kw["cancel_check"].__self__.wait(timeout=5)
        raise burn_subs.BurnCancelled()

    def cancel():
        if not started.is_set():
            tk_root.after(20, cancel)
            return
        buttons = [w for w in _widgets(tk_root) if isinstance(w, ttk.Button)]
        next(w for w in buttons if str(w.cget("text")) == "Cancel").invoke()

    monkeypatch.setattr(sp.html_transcript, "write_page", writer)
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **kw: str(tmp_path / "talk.html"))
    _act(tk_root, "Save…")
    tk_root.after(100, cancel)
    result = sp.save_shareable_page(tk_root, segments=[dict(SEGS[0], end=10)], media_path=str(media),
                                    json_path=str(tmp_path / "talk.json"))
    assert not result and seen == [True, "embedded"]
    assert list(tmp_path.iterdir()) == [media]


def test_load_transcript_and_chapters(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps([{"start": 0, "end": 1, "text": "x"}, 5]), encoding="utf-8")
    assert sp.load_transcript(str(path)) == [{"start": 0, "end": 1, "text": "x"}]
    assert sp.load_chapters(str(path)) == []
    (tmp_path / "a.chapters.json").write_text(json.dumps([{"title": "c", "start": 0}, "x"]),
                                              encoding="utf-8")
    assert sp.load_chapters(str(path)) == [{"title": "c", "start": 0}]
    (tmp_path / "a.chapters.json").write_text("{broken", encoding="utf-8")
    assert sp.load_chapters(str(path)) == []
    bad = tmp_path / "b.json"
    bad.write_text(json.dumps({"api_key": "dummy-credential-A"}), encoding="utf-8")
    with pytest.raises(ValueError):
        sp.load_transcript(str(bad))


def test_viewer_exports_its_in_memory_segments(monkeypatch):
    from app.dialogs import transcript_viewer as tv

    calls: list[dict] = []
    monkeypatch.setattr(sp, "save_shareable_page", lambda master, **kw: calls.append(kw))
    edited = [{"start": 0, "end": 1, "text": "edited, not saved"}]
    viewer = SimpleNamespace(segments=edited, media_path="m.mp3", json_path="t.json",
                             chapters=[{"title": "c"}], language="English")
    tv.TranscriptViewer._save_shareable_page(viewer)  # type: ignore[arg-type]
    assert calls == [{"segments": edited, "media_path": "m.mp3", "json_path": "t.json",
                      "chapters": [{"title": "c"}], "language": "en"}]


def test_last_result_card_reads_the_json_and_sidecar(tmp_path, monkeypatch):
    from app.app import App

    json_path = tmp_path / "a.json"
    json_path.write_text(json.dumps(SEGS), encoding="utf-8")
    (tmp_path / "a.chapters.json").write_text(json.dumps([{"title": "c", "start": 0}]),
                                              encoding="utf-8")
    calls: list[dict] = []
    monkeypatch.setattr(sp, "save_shareable_page", lambda master, **kw: calls.append(kw))
    App._save_shareable_page_for(SimpleNamespace(), "a.mp3", str(json_path), "fa")  # type: ignore[arg-type]
    assert calls == [{"segments": SEGS, "media_path": "a.mp3", "json_path": str(json_path),
                      "chapters": [{"title": "c", "start": 0}], "language": "fa"}]


def test_save_and_open_never_opens_a_non_page_file(tk_root, tmp_path, monkeypatch):
    out = tmp_path / "t.bat"
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: str(out))
    opened: list[str] = []
    monkeypatch.setattr(sp, "open_in_browser", lambda path, master: opened.append(path))
    _act(tk_root, "Save and open in browser")
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json")) == str(out)
    assert out.is_file() and opened == []


@pytest.mark.parametrize("which", ["json", "media"])
def test_never_saves_over_the_transcript_or_media(tk_root, tmp_path, monkeypatch, which):
    json_path = tmp_path / "t.json"
    json_path.write_text("[]", encoding="utf-8")
    media = tmp_path / "t.mp3"
    media.write_bytes(b"audio")
    target = json_path if which == "json" else media
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: str(target).upper())
    errors: list[str] = []
    monkeypatch.setattr(sp.messagebox, "showerror", lambda *a, **_k: errors.append(a[1]))
    _act(tk_root, "Save…")
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=str(media),
                                  json_path=str(json_path)) is None
    assert errors and json_path.read_text(encoding="utf-8") == "[]"
    assert media.read_bytes() == b"audio"


@pytest.mark.parametrize("which", ["json", "media"])
def test_the_overwrite_guard_does_not_rely_on_normcase(tk_root, tmp_path, monkeypatch, which):
    """macOS folds no case in os.path.normcase yet its volumes ignore case: ask the filesystem."""
    import os
    import posixpath

    json_path = tmp_path / "t.json"
    json_path.write_text("[]", encoding="utf-8")
    media = tmp_path / "t.mp3"
    media.write_bytes(b"audio")
    target = json_path if which == "json" else media
    if not (tmp_path / "T.JSON").exists():
        pytest.skip("case-sensitive volume: a case variant is another file")
    monkeypatch.setattr(os.path, "normcase", posixpath.normcase)
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **_k: str(target).upper())
    errors: list[str] = []
    monkeypatch.setattr(sp.messagebox, "showerror", lambda *a, **_k: errors.append(a[1]))
    _act(tk_root, "Save…")
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=str(media),
                                  json_path=str(json_path)) is None
    assert errors and json_path.read_text(encoding="utf-8") == "[]"
    assert media.read_bytes() == b"audio"


def test_escape_is_wired_to_cancel(tk_root, tmp_path, monkeypatch):
    # Click-through test 2026-10-21: Escape left the dialog open. A key event needs the keyboard
    # focus, which a background test process does not get on Windows, so the binding is checked
    # and the dialog is then cancelled the same way.
    found: list[str] = []

    def check() -> None:
        dialog = next(w for w in tk_root.winfo_children() if w.winfo_class() == "Toplevel")
        found.append(dialog.bind("<Escape>"))
        dialog.destroy()

    tk_root.after(50, check)
    assert sp.save_shareable_page(tk_root, segments=SEGS, media_path=None,
                                  json_path=str(tmp_path / "t.json")) is None
    assert found and found[0]
