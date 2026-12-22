"""The status line under the tabs (app/widgets/status_bar.py) and what App.log puts there."""
from __future__ import annotations

import types

import pytest

tk = pytest.importorskip("tkinter")

from app.app import App  # noqa: E402
from app.domain.log_line import for_details, for_person  # noqa: E402
from app.widgets.console import build_console  # noqa: E402
from app.widgets.status_bar import MAX_PROBLEMS, StatusBar, clip_to_width  # noqa: E402


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    r.geometry("800x400+40+40")
    try:
        yield r
    finally:
        r.destroy()


@pytest.fixture
def app(root):
    """App.log on a stand-in: the status bar, the pane and the log file only."""
    lines: list[str] = []
    bar = StatusBar(root)
    bar.pack(side="bottom", fill="x")
    stand_in = types.SimpleNamespace(
        status_bar=bar, txt=build_console(bar.body, theme="light"), lines=lines,
        _ui_logger=types.SimpleNamespace(info=lines.append),
    )
    stand_in.log = lambda message: App.log(stand_in, message)  # type: ignore[arg-type]
    return stand_in


def test_every_message_is_logged_and_only_some_are_told(app):
    app.log("Loading Whisper model")
    app.log(for_details("Burn-subs failed: exit 1"))
    app.log(for_person("Saved talk.srt", detail="Wrote C:/out/talk.srt"))
    logged = ["Loading Whisper model", "Burn-subs failed: exit 1", "Wrote C:/out/talk.srt"]
    assert app.lines == logged
    assert app.txt.get("1.0", "end").split("\n")[:3] == logged
    assert app.status_bar.message == "Saved talk.srt"
    assert app.status_bar.problems == ()


def test_a_routine_message_never_replaces_a_problem(app, root):
    app.log("Could not save the file")
    app.log(for_person("Saved talk.srt"))
    root.update()
    assert app.status_bar.problems == ("Could not save the file",)
    assert app.status_bar.problem_row.winfo_ismapped()
    assert app.status_bar.message == "Saved talk.srt"
    app.status_bar.dismiss_button.invoke()
    root.update()
    assert not app.status_bar.problem_row.winfo_ismapped()
    assert app.status_bar.message == "Saved talk.srt"


def test_many_problems_keep_a_bounded_height_and_a_count(app):
    for number in range(MAX_PROBLEMS + 4):
        app.log(for_person(f"file{number}.mp3: bad", problem=True))
    app.log(for_person("file6.mp3: bad", problem=True))  # the same again adds no row
    rows = [str(label.cget("text")) for row, label in app.status_bar._rows if row.winfo_manager()]
    assert rows == ["file6.mp3: bad", "file5.mp3: bad", "file4.mp3: bad  (+4)"]


def test_details_are_hidden_until_asked_and_the_choice_is_reported(root):
    chosen: list[bool] = []
    bar = StatusBar(root, on_details=chosen.append)
    bar.pack(side="bottom", fill="x")
    root.update()
    assert not bar.body.winfo_ismapped()
    bar.toggle_link.focus_force()
    root.update()
    bar.toggle_link.event_generate("<Return>")
    root.update()
    assert bar.details_open and bar.body.winfo_manager() == "pack"
    bar.toggle_link.event_generate("<Button-1>")
    root.update()
    assert not bar.details_open
    assert chosen == [True, False]
    assert StatusBar(root, details_open=True).body.winfo_manager() == "pack"


def test_a_long_message_does_not_push_the_toggle_out(root):
    bar = StatusBar(root)
    bar.pack(side="bottom", fill="x")
    bar.say("Saved " + "a very long name " * 40)
    root.update()
    assert bar.toggle_link.winfo_ismapped()
    assert bar.toggle_link.winfo_rootx() + bar.toggle_link.winfo_width() <= root.winfo_rootx() + root.winfo_width()
    assert str(bar.message_label.cget("text")).endswith("…")


def test_clip_to_width():
    assert clip_to_width("abcdef", 6, len) == "abcdef"
    assert clip_to_width("abcdef", 4, len) == "abc…"


def test_a_problem_opens_the_details_for_as_long_as_it_stands(root):
    """What led to it is in the details; the remembered choice stays as the person left it."""
    chosen: list[bool] = []
    bar = StatusBar(root, on_details=chosen.append)
    bar.say("Saved talk.srt")
    assert not bar.details_open
    bar.say("Could not save the file", problem=True)
    assert bar.details_open
    bar.dismiss()
    assert not bar.details_open and chosen == []
    bar.say("Could not save the file", problem=True)
    bar.set_details(False)  # closed by hand while the problem still stands
    assert not bar.details_open and bar.problems and chosen == []
    bar.set_details(True)
    bar.say("And another", problem=True)
    bar.dismiss()
    assert bar.details_open and chosen == [True]  # opened by the person: it stays open


def test_a_closed_problem_gives_its_room_back(root):
    bar = StatusBar(root)
    bar.pack(side="bottom", fill="x")
    root.update()
    before = bar.winfo_reqheight()
    bar.say("Could not save the file", problem=True)
    root.update()
    assert bar.winfo_reqheight() > before
    bar.dismiss()
    root.update()
    assert bar.winfo_reqheight() == before


def test_clear_takes_only_the_routine_message(root):
    bar = StatusBar(root)
    bar.say("Model is required")
    bar.say("Could not save the file", problem=True)
    bar.clear()
    assert bar.message == "" and bar.problems == ("Could not save the file",)


def test_the_pane_can_be_read_but_not_typed_in(app):
    app.log("one")
    assert str(app.txt.cget("state")) == "disabled"
    app.txt.insert("end", "typed")
    app.log("two")
    assert app.txt.get("1.0", "end-1c") == "one\ntwo\n"


def test_a_librarys_own_log_line_goes_to_the_file_only(app):
    line = "2026-12-22 23:16:42,063 WARNING core.transcriber could not read the tag"
    app.log(line)
    app.log("[file=a.mp3] " + line)
    assert app.lines == [line, "[file=a.mp3] " + line]
    assert app.txt.get("1.0", "end-1c") == "" and app.status_bar.problems == ()


def test_the_details_choice_is_remembered(monkeypatch):
    saved: list[dict[str, object]] = []
    monkeypatch.setattr("app.app.save_config", lambda cfg: saved.append(dict(cfg)))
    seen: list[str] = []
    stand_in = types.SimpleNamespace(app_config={}, txt=types.SimpleNamespace(see=seen.append))
    App._save_log_details_pref(stand_in, True)  # type: ignore[arg-type]
    assert saved == [{"log_details_open": True}] and seen == ["end"]


def test_the_words_of_a_recording_and_file_names_are_no_problem(app):
    app.status_var = types.SimpleNamespace(set=lambda _t: None)
    for message in ("[file=error.mp3] [12%] 00:00:01 --> 00:00:03 | an error, it failed",
                    "[file=error.mp3] Processing: C:/x/error.mp3",
                    "CUDA ran out of memory; retrying with int8"):
        App.model_status(app, message)  # type: ignore[arg-type]
    assert app.status_bar.problems == () and len(app.lines) == 3
    App.model_status(app, "[file=a.mp3] Speaker detection failed: no model")  # type: ignore[arg-type]
    assert app.status_bar.problems == ("a.mp3: Speaker detection failed: no model",)
