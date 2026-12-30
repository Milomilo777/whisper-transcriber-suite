"""Last result card: its height stays bounded however many files a run wrote.

With 7 output files the card grew until the drop zone and the log pane were squeezed to
one line. The file list now scrolls after LAST_RESULT_MAX_ROWS rows, and the Transcribe tab
scrolls as a whole when the window is shorter than it.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

tk = pytest.importorskip("tkinter")
from tests.app.tk_pump import pump as _update
from tkinter import ttk  # noqa: E402

from app import app as appmod  # noqa: E402
from app.widgets import tabs  # noqa: E402
from app.domain.log_line import to_person  # noqa: E402
from core.task import TranscriptionTask  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError:  # pragma: no cover - headless box
        pytest.skip("no display")
    r.withdraw()
    yield r
    r.destroy()


def _buttons(widget, out=None):
    out = [] if out is None else out
    for child in widget.winfo_children():
        if isinstance(child, ttk.Button):
            out.append(child)
        _buttons(child, out)
    return out


def _open_files(fake) -> None:
    """The saved files are folded: open them as a click on their line does."""
    header = next(w for w in _all(fake.last_result_body) if w.winfo_class() == "TLabel"
                  and "Saved" in str(w.cget("text")))
    header.event_generate("<Button-1>")
    _update(header.winfo_toplevel())


def _card(root, tmp_path, count: int, names: "list[str] | None" = None, **task_fields):
    out_dir = tmp_path / f"n{count}"
    out_dir.mkdir()
    paths = []
    for name in names or [f"clip.fmt{i}" for i in range(count)]:
        p = out_dir / name
        p.write_bytes(b"x" * 300)
        paths.append(str(p))
    task = TranscriptionTask(str(out_dir / "clip.mp3"))
    task.output_paths = paths
    for name, value in task_fields.items():
        setattr(task, name, value)
    opened: list[str] = []
    outer = ttk.Frame(root)
    outer.pack()
    frame = ttk.Frame(outer)  # gridded by the first result, as on the tab
    fake = SimpleNamespace(
        last_result_frame=frame, last_result_body=ttk.Frame(frame), tray=None, log=MagicMock(), nb=MagicMock(),
        t1=object(), app_config={}, chime_on_complete_var=None, sync_transcribe_ready=MagicMock(),
        _open_file=opened.append, _open_folder=MagicMock(),
        open_transcript_viewer_for=MagicMock(), _save_shareable_page_for=MagicMock(),
    )
    appmod.App.show_last_result(fake, task)  # type: ignore[arg-type]
    root.update_idletasks()
    return fake, paths, opened


def _height(fake) -> int:
    _open_files(fake)
    return fake.last_result_body.winfo_reqheight()


def test_card_height_does_not_grow_past_the_cap(root, tmp_path) -> None:
    heights = {n: _height(_card(root, tmp_path, n)[0]) for n in (1, 4, 5, 7, 30)}
    assert heights[1] < heights[4]  # a few files still grow the card, as before
    assert heights[5] == heights[7] == heights[30]  # then it stops
    assert heights[30] < heights[4] + 40  # at about the 4-row size, not 30 rows


def test_few_files_are_not_wrapped_in_a_scroller(root, tmp_path) -> None:
    fake, _paths, _opened = _card(root, tmp_path, tabs.LAST_RESULT_MAX_ROWS)
    _open_files(fake)
    kinds: list[str] = []

    def walk(w):
        kinds.append(w.winfo_class())
        for c in w.winfo_children():
            walk(c)

    walk(fake.last_result_body)
    assert "Canvas" not in kinds and "TScrollbar" not in kinds


def test_long_list_scrolls_and_every_file_stays_reachable(root, tmp_path) -> None:
    fake, paths, opened = _card(root, tmp_path, 12)
    _open_files(fake)
    canvas = next(c for c in _all(fake.last_result_body) if c.winfo_class() == "Canvas")
    assert any(w.winfo_class() == "TScrollbar" for w in _all(fake.last_result_body))
    open_buttons = [b for b in _buttons(fake.last_result_body) if str(b.cget("text")) == "Open"]
    assert len(open_buttons) == len(paths)  # nothing was dropped, only hidden by the scroll
    for button in open_buttons:
        button.invoke()
    assert opened == paths
    assert canvas.yview()[0] == 0.0 and canvas.yview()[1] < 1.0
    # The wheel scrolls the list (X11 button 5 = down) and stops there: the page must not scroll too.
    canvas.event_generate("<Button-5>")
    _update(root)
    assert canvas.yview()[0] > 0.0
    # Tab focus on the last button scrolls it into view.
    open_buttons[-1].focus_force()
    open_buttons[-1].event_generate("<FocusIn>")
    _update(root)
    assert canvas.yview()[1] == pytest.approx(1.0, abs=0.01)


def _all(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _all(child)


def _texts(fake) -> list[str]:
    return [str(w.cget("text")) for w in _all(fake.last_result_body) if w.winfo_class() in ("TLabel", "TButton")]


def test_open_transcript_is_the_first_button_and_stands_before_the_files(root, tmp_path) -> None:
    """The buttons came after the file list and fell out of sight in a small window."""
    fake, paths, _opened = _card(root, tmp_path, 0, names=["clip.srt", "clip.json"])
    buttons = _buttons(fake.last_result_body)
    assert [str(b.cget("text")) for b in buttons[:2]] == ["Open transcript", "Open folder"]
    assert str(buttons[0].cget("style")) == "Accent.TButton"
    texts = _texts(fake)
    saved = next(i for i, text in enumerate(texts) if "Saved 1 output file" in text)
    assert texts.index("Open transcript") < saved
    buttons[0].invoke()
    assert fake.open_transcript_viewer_for.call_args.args[:2] == (str(tmp_path / "n0" / "clip.mp3"), paths[1])


def test_a_run_without_a_json_opens_its_text_file(root, tmp_path) -> None:
    fake, paths, opened = _card(root, tmp_path, 0, names=["clip.txt"])
    assert fake.last_result_open_btn is not None
    fake.last_result_open_btn.invoke()
    assert opened == paths


def test_the_files_are_folded_and_a_json_has_no_row(root, tmp_path) -> None:
    fake, _paths, _opened = _card(root, tmp_path, 0, names=["clip.srt", "clip.json", "clip.chapters.json"])
    assert any("Saved 1 output file in" in text for text in _texts(fake))  # as many as it lists
    _open_files(fake)
    rows = [text for text in _texts(fake) if "•" in text]
    assert len(rows) == 1 and "clip.srt" in rows[0]


def test_a_run_that_wrote_only_a_json_still_names_a_file(root, tmp_path) -> None:
    fake, _paths, _opened = _card(root, tmp_path, 0, names=["clip.json"])
    assert any("Saved 1 output file in" in text for text in _texts(fake))


def test_an_empty_file_of_a_silent_recording_is_no_result(root, tmp_path) -> None:
    fake, paths, _opened = _card(root, tmp_path, 0, names=["clip.srt", "clip.json"], no_speech=True)
    assert any("Saved 1 output file in" in text for text in _texts(fake))  # it holds something
    with open(paths[0], "wb"):
        pass
    fake.last_result_body = ttk.Frame(fake.last_result_frame)
    appmod.App.show_last_result(fake, _silent(tmp_path, paths))  # type: ignore[arg-type]
    assert not any("output file" in text for text in _texts(fake)) and "Open folder" in _texts(fake)


def _silent(tmp_path, paths) -> TranscriptionTask:
    task = TranscriptionTask(str(tmp_path / "clip.mp3"))
    task.output_paths, task.no_speech = paths, True
    return task


def test_the_speed_and_the_device_are_in_the_details_only(root, tmp_path) -> None:
    fake, _paths, _opened = _card(
        root, tmp_path, 0, names=["clip.srt"], detected_language="en", speed_x=11.5, speed_audio_s=2520.0,
        speed_seconds=219.0, speed_model="small", speed_device="cpu")
    assert "English" in _texts(fake)
    assert not any("CPU" in text or "11.5x" in text for text in _texts(fake))
    said, = fake.log.call_args.args
    assert "11.5x" in said and "CPU" in said and "11.5x" not in to_person(said)[0]


def _host(root, history):
    frame = ttk.Frame(root)
    host = SimpleNamespace(
        last_result_frame=frame, last_result_body=ttk.Frame(frame), tray=MagicMock(), log=MagicMock(),
        nb=MagicMock(), t1=object(), app_config={}, chime_on_complete_var=MagicMock(), bell=MagicMock(),
        sync_transcribe_ready=MagicMock(), history=history, _closing=False, post_to_main=lambda call: call(),
        note_job_success=MagicMock(), offer_first_file_result=MagicMock(), open_transcript_viewer_for=MagicMock(),
    )
    host.frame = frame
    return host


def _saved_row(folder, name: str, row_id: int):
    out = folder / f"{name}.json"
    out.write_text('[{"start": 0, "end": 1, "text": "hello"}]', encoding="utf-8")
    return {"id": row_id, "file_path": str(folder / f"{name}.mp3"), "status": "finished", "task": "transcribe",
            "language": "fr", "output_paths": [str(out)], "run_options": {}}


def test_after_a_restart_the_card_shows_the_newest_saved_result_without_a_sound(root, tmp_path) -> None:
    host = _host(root, SimpleNamespace(list_transcriptions=lambda limit: [_saved_row(tmp_path, "talk", 3)]))
    appmod.App._load_last_result(host)  # type: ignore[arg-type]
    texts = _texts(host)
    assert host.frame.winfo_manager() == "grid"
    assert any("talk.mp3" in text for text in texts) and "French" in texts
    host.last_result_open_btn.invoke()
    assert host.open_transcript_viewer_for.call_args.args[1] == str(tmp_path / "talk.json")
    for told in (host.log, host.bell, host.tray.notify, host.note_job_success, host.offer_first_file_result):
        told.assert_not_called()
    assert "_last_result_source" not in vars(host)  # the next step stays "Browse files"


def test_a_result_of_this_session_is_not_replaced_and_no_history_shows_nothing(root, tmp_path) -> None:
    rows = [_saved_row(tmp_path, "talk", 3)]
    host = _host(root, SimpleNamespace(list_transcriptions=lambda limit: rows))
    host._last_result_source = "new.mp3"
    appmod.App._load_last_result(host)  # type: ignore[arg-type]
    assert not host.frame.winfo_manager()
    cleared = _host(root, SimpleNamespace(list_transcriptions=lambda limit: rows))
    cleared.app_config = {"recent_files_dismissed_through": 3}
    broken = _host(root, SimpleNamespace(list_transcriptions=MagicMock(side_effect=OSError)))
    for quiet in (cleared, broken, _host(root, None),
                  _host(root, SimpleNamespace(list_transcriptions=lambda limit: []))):
        appmod.App._load_last_result(quiet)  # type: ignore[arg-type]
        assert not quiet.frame.winfo_manager()
        quiet.log.assert_not_called()


def test_the_result_names_the_language(root, tmp_path) -> None:
    """A wrong pick writes nonsense under a green tick; only the language tells why."""
    picked, _p, _o = _card(root, tmp_path, 0, names=["clip.srt"], language="fr", detected_language="en")
    assert any(text.startswith("French") for text in _texts(picked))
    (tmp_path / "n0" / "clip.srt").unlink()
    (tmp_path / "n0").rmdir()
    found, _p, _o = _card(root, tmp_path, 0, names=["clip.srt"], detected_language="en", language_probability=0.3)
    assert any(text.startswith("English (not sure)") for text in _texts(found))


def test_the_card_appears_with_its_first_result(root, tmp_path) -> None:
    fake, _paths, _opened = _card(root, tmp_path, 1)
    assert fake.last_result_frame.winfo_manager() == "grid"


def test_transcribe_tab_scrolls_when_the_window_is_short() -> None:
    # The tab sits in fit_or_scroll like the other tall tabs, so a tall card never
    # pushes the drop zone out of view or the log below the tabs down to one line.
    assert "build_transcribe_tab(self, fit_or_scroll(self.t1))" in inspect.getsource(
        appmod.App._build_tabs
    )


def test_a_run_without_speech_lists_no_files_not_even_older_ones(root, tmp_path) -> None:
    """No speech: the worker wrote no files (deep review, 2026-10-21). The card says so, and
    must not list a clip.srt an earlier run left next to the recording, nor call the missing
    files an error."""
    (tmp_path / "clip.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nold\n", encoding="utf-8")
    task = TranscriptionTask(str(tmp_path / "clip.mp3"))
    task.output_paths = []
    task.no_speech = True
    outer = ttk.Frame(root)
    outer.pack()
    frame = ttk.Frame(outer)  # gridded by the first result, as on the tab
    fake = SimpleNamespace(
        last_result_frame=frame, last_result_body=ttk.Frame(frame), tray=None, log=MagicMock(), nb=MagicMock(),
        t1=object(), app_config={}, chime_on_complete_var=None,
        _open_file=MagicMock(), _open_folder=MagicMock(),
        open_transcript_viewer_for=MagicMock(), _save_shareable_page_for=MagicMock(),
    )
    appmod.App.show_last_result(fake, task)  # type: ignore[arg-type]
    texts = [str(w.cget("text")) for w in _all(fake.last_result_body) if w.winfo_class() == "TLabel"]
    assert "No speech was found in clip.mp3" in texts
    assert not any("clip.srt" in t for t in texts)
    assert not any("no output files were found" in t for t in texts)
    assert not [b for b in _buttons(fake.last_result_body) if str(b.cget("text")) == "Open"]


@pytest.mark.parametrize(("source", "names", "offered"), [
    ("clip.MP4", ["clip.srt", "clip.json"], True),
    ("clip.mp4", ["clip.json"], False),  # nothing to draw into the picture
    ("clip.mp3", ["clip.srt", "clip.json"], False),  # no picture
])
def test_a_video_with_subtitles_offers_a_subtitled_video(root, tmp_path, source, names, offered) -> None:
    media = str(tmp_path / source)
    fake, _paths, _opened = _card(root, tmp_path, 0, names=names, file_path=media)
    fake._burn_subs_for = MagicMock()
    buttons = [b for b in _buttons(fake.last_result_body) if str(b.cget("text")) == "Make subtitled video"]
    assert len(buttons) == offered
    for button in buttons:
        button.invoke()
        assert fake._burn_subs_for.call_args.args[0].file_path == media


@pytest.mark.parametrize("fields, said", [({"not_in_history": True}, True), ({}, False),
                                          ({"not_in_history": True, "no_speech": True}, False)])
def test_the_card_says_when_history_lacks_the_result(root, tmp_path, fields, said):
    fake = _card(root, tmp_path, 1, **fields)[0]
    texts = [str(w.cget("text")) for w in _all(fake.last_result_body) if w.winfo_class() == "TLabel"]
    assert any("not listed in History" in text for text in texts) is said


def test_retained_speech_card_only_suggests_language(root, tmp_path):
    fake, _, _ = _card(root, tmp_path, 0, names=["clip.srt"], no_speech=True, empty_hint="no_text")
    texts = _texts(fake)
    assert texts.count("No words recognized. Check the language.") == 1
    assert not any("No speech was found" in text or "recording has sound" in text for text in texts)


def test_translation_uses_only_recorded_outputs(root, tmp_path, monkeypatch):
    from app.dialogs import translate_subtitles
    opened = []
    monkeypatch.setattr(translate_subtitles, "open_translation",
                        lambda parent, path, **kw: opened.append(path))
    fake, paths, _ = _card(root, tmp_path, 1, names=["clip (2).srt", "clip.chapters.json"])
    next(b for b in _buttons(fake.last_result_body) if b["text"] == "Translate subtitles…").invoke()
    assert opened == [paths[0]]
    for count, names in enumerate([["a.srt", "b.srt"], ["clip.chapters.json"], ["clip.txt"]], 2):
        fake, paths, _ = _card(root, tmp_path, count, names=names)
        assert not any(b["text"] == "Translate subtitles…" for b in _buttons(fake.last_result_body))
