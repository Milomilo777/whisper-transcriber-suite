"""The status line under the tabs (app/widgets/status_bar.py) and what App.log puts there."""
from __future__ import annotations

import types

import pytest

tk = pytest.importorskip("tkinter")

from app.app import App  # noqa: E402
from app.domain.log_line import for_details, for_person  # noqa: E402
from app.widgets.console import build_console  # noqa: E402
from app.widgets.status_bar import MAX_PROBLEMS, StatusBar, clip_to_lines, clip_to_width, line_count  # noqa: E402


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


def test_a_problem_never_opens_the_details_itself(root):
    """The technical log took a third of the window and pushed the Transcribe button out."""
    chosen: list[bool] = []
    bar = StatusBar(root, on_details=chosen.append)
    bar.say("Could not save the file", problem=True)
    assert not bar.details_open and bar.problems
    bar.set_details(True)
    bar.say("And another", problem=True)
    bar.dismiss()
    assert bar.details_open and chosen == [True]  # opened by the person: it stays open


def test_a_problem_takes_the_older_routine_message_away(root):
    """"Saved 4 output files" of the job before stood under the new failure."""
    bar = StatusBar(root)
    bar.say("Saved 4 output files")
    bar.say("Could not save the file", problem=True)
    assert bar.message == "" and str(bar.message_label.cget("text")) == ""
    bar.say("Saved 1 output file")
    assert bar.message == "Saved 1 output file" and bar.problems == ("Could not save the file",)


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
    bar.say("Could not save the file", problem=True)
    bar.say("Model is required")
    bar.clear()
    assert bar.message == "" and bar.problems == ("Could not save the file",)


def test_model_is_required_goes_once_the_model_is_there(root):
    bar = StatusBar(root)
    status = tk.StringVar(root, "Model is required")
    there: list[int] = []
    host = types.SimpleNamespace(status_bar=bar, status_var=status, _model_bytes_present=lambda: bool(there))
    bar.say("talk.mp3: Model is required", problem=True)
    bar.say("Model is required", problem=True)
    bar.say("Model is required")
    App._withdraw_model_required(host)  # type: ignore[arg-type]
    assert bar.message == status.get() == "Model is required" and len(bar.problems) == 2
    there.append(1)
    App._withdraw_model_required(host)  # type: ignore[arg-type]
    assert bar.message == status.get() == "" and bar.problems == ("talk.mp3: Model is required",)
    bar.say("Saved 1 output file")
    App._withdraw_model_required(host)  # type: ignore[arg-type]
    assert bar.message == "Saved 1 output file"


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
                    "[file=error.mp3] [0.00 --> 3.20] an error, it failed",
                    "CUDA ran out of memory; retrying with int8"):
        App.model_status(app, message)  # type: ignore[arg-type]
    assert app.status_bar.problems == () and len(app.lines) == 4
    App.model_status(app, "[file=a.mp3] WARN: Alignment skipped: no model")  # type: ignore[arg-type]
    assert app.status_bar.problems == ("a.mp3: Alignment skipped: no model",)
    assert app.lines[-1] == "[file=a.mp3] WARN: Alignment skipped: no model"


def _row_texts(bar) -> list[str]:
    return [str(label.cget("text")) for row, label in bar._rows if row.winfo_manager()]


@pytest.mark.parametrize("text", ["ffmpeg failed to burn subtitles: " + "some words " * 90, "C:/x/" + "y" * 995])
def test_a_long_problem_takes_two_lines_and_stays_whole_on_hover(root, text):
    root.geometry("800x700+40+40")
    bar = StatusBar(root)
    bar.pack(side="bottom", fill="x")
    root.update()
    bar.say("short", problem=True)
    root.update()
    one = bar._rows[0][1].winfo_height()
    bar.say(text, problem=True)
    root.update()
    assert _row_texts(bar)[0].endswith("…")
    assert one < bar._rows[0][1].winfo_height() <= 2 * one
    assert root.winfo_width() == 800
    assert bar._hidden_text(0) == text.strip() or bar._hidden_text(0) == text
    assert bar._hidden_text(1) == ""


def test_a_low_window_shows_one_problem_and_the_count(root):
    root.geometry("800x400+40+40")
    bar = StatusBar(root)
    bar.pack(side="bottom", fill="x")
    root.update()
    for number in range(3):
        bar.say(f"file{number}.mp3: bad", problem=True)
    root.update()
    assert _row_texts(bar) == ["file2.mp3: bad  (+2)"]


def test_clip_to_lines_breaks_where_tk_does():
    assert line_count("aaa bbb ccc", 7, len) == 2
    assert line_count("aaaaaaaaaa", 4, len) == 3
    assert clip_to_lines("aaa bbb", "", 7, 1, len) == "aaa bbb"
    cut = clip_to_lines("aaa bbb ccc ddd eee", " (+3)", 9, 2, len)
    assert cut.endswith("… (+3)") and line_count(cut, 9, len) <= 2


@pytest.mark.parametrize("before, left", [(9e12, ("other.mp3: Failed.",)), (0.0, None), (None, None)])
def test_a_later_success_takes_away_what_was_told_about_that_file(app, before, left):
    for path in ("C:/a/talk.mp3", "C:/a/other.mp3"):
        name = path.rsplit("/")[-1]
        app.log(for_person(f"{name}: Failed.", problem=True, path=path))
    told = app.status_bar.problems
    app.status_bar.settle("C:/a/talk.mp3", before)  # before = when the job that ended well started
    assert app.status_bar.problems == (left if left is not None else told)
    assert app.status_bar.problem_row.winfo_manager()


def test_two_files_of_one_name_do_not_answer_for_each_other(app):
    app.log(for_person("talk.mp3: Failed.", problem=True, path="C:/a/talk.mp3"))
    app.log(for_person("talk.mp3: Failed.", problem=True, path="C:/b/talk.mp3"))
    app.log(for_person("Settings not saved", problem=True))
    app.status_bar.settle("C:/b/talk.mp3", 9e12)
    assert app.status_bar.problems == ("talk.mp3: Failed.", "Settings not saved")


@pytest.mark.parametrize("present, words", [(True, "could not start"), (False, "Model is required")])
def test_a_refused_model_download_is_not_an_engine_failure(present, words):
    from app.app import _model_did_not_load

    line = _model_did_not_load(types.SimpleNamespace(_model_bytes_present=lambda: present), "C:/a/talk.mp3", "why")
    assert words in line.person and line.person.startswith("talk.mp3") and line.path == "C:/a/talk.mp3"
    assert line == "why"


def test_a_finished_job_settles_its_file(app):
    app.log(for_person("talk.mp3: Model is required", problem=True, path="C:/a/talk.mp3"))
    app.chime_on_complete_var = app.tray = None
    task = types.SimpleNamespace(file_path="C:/a/talk.mp3", start_time=9e12, output_paths=[], no_speech=True)
    App._announce_last_result(app, task, ["C:/a/talk.srt"], 1)  # type: ignore[arg-type]
    assert "talk.mp3: Model is required" in app.status_bar.problems  # nothing was recognised
    task.no_speech = False
    App._announce_last_result(app, task, ["C:/a/talk.srt"], 1)  # type: ignore[arg-type]
    assert not [text for text in app.status_bar.problems if "Model is required" in text]


@pytest.mark.parametrize("platform, closing, told", [("linux", False, 1), ("linux", True, 0), ("win32", False, 0)])
def test_a_finished_job_is_announced_on_linux_when_the_tray_icon_is_gone(app, monkeypatch, platform, closing, told):
    from app import app as app_module

    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(app_module, "sys", types.SimpleNamespace(platform=platform))
    monkeypatch.setattr(app_module.desktop_alert, "post_linux", lambda text, title: asked.append((text, title)))
    monkeypatch.setattr(app_module.desktop_alert, "job_done", lambda *_args: None)
    app.chime_on_complete_var = app.tray = None
    app._closing = closing
    task = types.SimpleNamespace(file_path="C:/a/talk.mp3", start_time=9e12, output_paths=[])
    App._announce_last_result(app, task, ["C:/a/talk.srt"], 1)  # type: ignore[arg-type]
    assert asked == [("Wrote 1 output file for talk.mp3", "Whisper Transcriber Suite — transcription done")] * told


def test_a_line_after_the_program_was_closed_goes_to_the_file_only():
    """A question can still be open when the program is closed; its answer is logged afterwards."""
    try:
        r = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    lines: list[str] = []
    pane = tk.Text(r)
    late = types.SimpleNamespace(status_bar=StatusBar(r), txt=pane, winfo_exists=r.winfo_exists,
                                 _ui_logger=types.SimpleNamespace(info=lines.append))
    pane.destroy()
    with pytest.raises(tk.TclError):  # the program is open: a real fault is not hidden
        App.log(late, "first")  # type: ignore[arg-type]
    def answer():  # the window goes while its question still waits
        r.destroy()
        App.log(late, "second")  # type: ignore[arg-type]

    r.report_callback_exception = lambda *error: lines.append(repr(error))
    r.after(1, answer)
    r.mainloop()
    App.log(late, "third")  # type: ignore[arg-type]
    assert lines == ["first", "second", "third"]


def test_linux_batch_notifies_once(app, monkeypatch):
    from app import app as module

    notices = []
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.desktop_alert, "post_linux", lambda text, title: notices.append(text))
    app.chime_on_complete_var = app.tray = None
    app.queue = [types.SimpleNamespace(file_path=f"می‌روم{i}.wav", status="waiting",
                                       start_time=9e12, output_paths=[]) for i in range(30)]
    for task in app.queue:
        task.status = "finished"
        App._announce_last_result(app, task, ["a.txt"], 1)
    assert len(notices) == 1 and '30 files transcribed' in notices[0]


@pytest.mark.parametrize("end", ["error", "cancelled"])
def test_linux_batch_last_failed(app, monkeypatch, end):
    from app import app as module

    notices = []
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.desktop_alert, "post_linux", lambda text, title: notices.append(text))
    app.chime_on_complete_var = app.tray = None
    first = types.SimpleNamespace(file_path="a.wav", status="finished", start_time=9e12, output_paths=[])
    last = types.SimpleNamespace(status="waiting")
    app.queue = [first, last]
    App._announce_last_result(app, first, ["a.txt"], 1)
    last.status = end
    module.desktop_alert.job_ended(app, last)
    assert len(notices) == 1 and "1 file transcribed" in notices[0]


@pytest.mark.parametrize("paused", [True, False])
def test_linux_tray_batch_after_resume(app, monkeypatch, paused):
    from app import app as module

    notices = []
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.desktop_alert, "post_linux", lambda *_: None)
    app.chime_on_complete_var = None
    app.tray = types.SimpleNamespace(notify=lambda title, body: notices.append(body))
    app.queue = [types.SimpleNamespace(file_path="talk.wav", status="waiting",
                                       start_time=9e12, output_paths=[]) for _ in range(2)]
    if paused:
        app.queue[-1].status = "paused"
    for task in app.queue:
        assert not notices
        task.status = "finished"
        App._announce_last_result(app, task, ["a.txt"], 1)
    assert notices == ["Queue done: 2 files transcribed"]
