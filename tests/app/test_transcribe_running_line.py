"""The Transcribe tab names the job it started while that job runs.

After Transcribe the tab kept saying "Ready: talk.mp3" while talk.mp3 was being transcribed,
so a user who came back saw no sign of the job (deep review of tabs 1-3, 2026-10-21). The
pure part needs no Tk; the last test builds the window.
"""
from __future__ import annotations

import threading
import tkinter as tk
from unittest.mock import patch

import pytest

from app.widgets import tabs
from app.widgets.tabs import running_job_line
from core.task import TranscriptionTask
from tests.timing import HANG_TIMEOUT


def _task(path: str, status: str = "running", progress: int = 0, eta: float | None = None) -> TranscriptionTask:
    t = TranscriptionTask(path)
    t.status = status
    t.progress = progress
    t.live_eta_s = eta
    return t


def test_nothing_runs_no_line(tmp_path) -> None:
    media = str(tmp_path / "talk.mp3")
    assert running_job_line(media, [_task(media, status="finished", progress=100)]) == (None, "")
    assert running_job_line("", []) == (None, "")


def test_the_box_file_running_with_time_left(tmp_path) -> None:
    media = str(tmp_path / "talk.mp3")
    job = _task(media, progress=34, eta=6 * 60)
    task, line = running_job_line(media, [job])
    assert task is job
    assert line == "Transcribing talk.mp3 — 34%, about 6 min left"


def test_no_time_left_yet_and_under_a_minute(tmp_path) -> None:
    media = str(tmp_path / "talk.mp3")
    assert running_job_line(media, [_task(media, progress=3)])[1] == "Transcribing talk.mp3 — 3%"
    assert running_job_line(media, [_task(media, progress=97, eta=20)])[1] == (
        "Transcribing talk.mp3 — 97%, under 1 min left")


def test_a_paused_job_says_paused(tmp_path) -> None:
    media = str(tmp_path / "talk.mp3")
    assert running_job_line(media, [_task(media, status="paused", progress=40)])[1] == (
        "Paused: talk.mp3 — 40%")


def test_the_box_path_matches_a_quoted_or_differently_cased_path(tmp_path) -> None:
    media = str(tmp_path / "talk.mp3")
    job = _task(media, progress=10)
    assert running_job_line(f'"{media}"', [job])[0] is job


def test_a_new_file_in_the_box_keeps_its_ready_line(tmp_path) -> None:
    """The user picked the next file: its Ready line matters more than the running job."""
    running = str(tmp_path / "talk.mp3")
    assert running_job_line(str(tmp_path / "next.mp3"), [_task(running, progress=10)]) == (None, "")


def test_an_empty_box_shows_a_job_started_by_browse(tmp_path) -> None:
    """Several files picked with Browse never enter the box; the first running one shows."""
    a, b = str(tmp_path / "a.mp3"), str(tmp_path / "b.mp3")
    waiting, job = _task(a, status="waiting"), _task(b, progress=50)
    assert running_job_line("", [waiting, job])[0] is job


def test_a_download_job_is_not_shown(tmp_path) -> None:
    """A job a finished download started belongs to the Download tab."""
    media = str(tmp_path / "video.mp4")
    job = _task(media, progress=10)
    job.source_download = object()
    assert running_job_line("", [job]) == (None, "")


@pytest.fixture
def app(tmp_path):
    try:
        root = tk.Tk()
        root.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    from app.app import App
    from core.config import DEFAULT_CONFIG

    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=dict(DEFAULT_CONFIG)), \
         patch("app.app.save_config"):
        app_inst = App()
        try:
            yield app_inst
        finally:
            try:
                app_inst.destroy()
            except tk.TclError:
                pass


def test_the_tab_swaps_the_ready_line_and_show_in_queue_opens_the_row(app, tmp_path, monkeypatch) -> None:
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _p: None)
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    assert app.transcribe_ready_var.get().startswith("Ready: talk.mp3")
    assert not app.transcribe_job_panel.winfo_manager()

    job = _task(str(media), progress=34, eta=6 * 60)
    app.queue.append(job)
    app.refresh()
    assert app.transcribe_job_var.get() == "Transcribing talk.mp3 — 34%, about 6 min left"
    assert app.transcribe_job_panel.winfo_manager() and app.transcribe_show_in_queue_btn.winfo_manager()
    assert float(app.transcribe_job_bar.cget("value")) == 34
    cancelled: list = []
    monkeypatch.setattr(app, "cancel", cancelled.append)
    app.transcribe_cancel_btn.invoke()
    assert cancelled == [job]

    app.transcribe_show_in_queue_btn.invoke()
    assert app.nb.select() == str(app.t2)
    assert [app.row_map[i] for i in app.tree.selection()] == [job]

    job.status, job.progress = "finished", 100
    app.refresh()
    assert app.transcribe_ready_var.get().startswith("Ready: talk.mp3")
    assert not app.transcribe_job_panel.winfo_manager()


def _blue(app) -> list[str]:
    """The texts of the blue buttons a person sees on the Transcribe tab."""
    found: list[str] = []

    def walk(widget: tk.Misc) -> None:
        for child in widget.winfo_children():
            if child.winfo_class() == "TButton" and str(child.cget("style")) == "Accent.TButton" and shown(child):
                found.append(str(child.cget("text")))
            walk(child)

    def shown(widget: "tk.Misc | None") -> bool:
        while widget is not app.t1 and widget is not None:
            if widget.winfo_class() not in ("Canvas",) and not widget.winfo_manager():
                return False
            widget = widget.master
        return True

    walk(app.t1)
    return found


def test_one_blue_button_per_state(app, tmp_path, monkeypatch) -> None:
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _p: None)
    assert [text.strip(" .…") for text in _blue(app)] == ["Browse files"]
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    assert ["Transcribe" in text for text in _blue(app)] == [True]
    job = _task(str(media), progress=5)
    app.queue.append(job)
    app.refresh()
    assert _blue(app) == []  # it works by itself now; Cancel is not the thing to press
    written = tmp_path / "talk.srt"
    written.write_text("1\n", encoding="utf-8")
    job.output_paths, job.status, job.progress = [str(written)], "finished", 100
    app.show_last_result(job)
    app.refresh()
    assert _blue(app) == ["Open transcript"]
    other = tmp_path / "next.mp3"
    other.write_bytes(b"x" * 1024)
    app.fv.set(str(other))
    assert ["Transcribe" in text for text in _blue(app)] == [True]


def test_a_failed_job_says_why_where_it_was_started(app, tmp_path, monkeypatch) -> None:
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _p: None)
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    job = _task(str(media), status="error")
    job.error_reason = "The audio could not be decoded."
    app.queue.append(job)
    app.refresh()
    assert app.transcribe_job_var.get() == "talk.mp3: The audio could not be decoded."
    assert not app.transcribe_cancel_btn.winfo_manager() and not app.transcribe_job_bar.winfo_manager()
    assert app.transcribe_ready_var.get() == ""  # no green "Ready" beside it
    assert _blue(app) == []


def test_a_waiting_job_is_named_too(app, tmp_path) -> None:
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    job = _task(str(media), status="waiting")
    task, line, failed = tabs.transcribe_job(str(media), [job])
    assert task is job and line == "talk.mp3: waiting" and not failed


def test_a_cancelled_job_stays_while_its_worker_saves(app, tmp_path) -> None:
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    job = _task(str(media), status="cancelled", progress=22)
    app.queue.append(job)
    worker = {"task": job}
    with patch.object(app, "workers", [worker]):
        app.sync_transcribe_ready()
        assert app.transcribe_job_var.get() == "talk.mp3: cancelled at 22%"
        assert app.transcribe_resume_btn.winfo_manager() and app.transcribe_resume_btn.instate(["disabled"])
        job.resume_checkpoint_id = "abc"
        app.sync_transcribe_ready()
        assert app.transcribe_resume_btn.instate(["!disabled"])
        job.resume_checkpoint_id, worker["task"] = "", None
        app.sync_transcribe_ready()
        assert app.transcribe_job_var.get() == ""


def test_the_idle_tick_does_not_touch_the_box_file(app, tmp_path, monkeypatch) -> None:
    """App.refresh runs every 500 ms: with no job running it must not stat the box file again
    (a path on a sleeping network share would stall the window each time). The box's own
    trace still redraws the line when the text changes."""
    from app.widgets import tabs
    from core import watcher

    calls: list[str] = []
    monkeypatch.setattr(watcher, "cached_media_duration", lambda _path: None)
    real = tabs.file_ready_state
    monkeypatch.setattr(tabs, "file_ready_state", lambda text, *a, **k: calls.append(text) or real(text, *a, **k))
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    assert calls
    calls.clear()
    for _i in range(3):
        app.refresh()
    assert calls == []
    app.fv.set("")
    assert calls == [""]


def test_a_share_that_went_away_does_not_hold_the_window(app, tmp_path, monkeypatch) -> None:
    """After Cancel the box file is looked at again; on a frozen share that answer takes minutes."""
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _path: None)
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    job = _task(str(media), progress=22)
    app.queue.append(job)
    app.sync_transcribe_ready()
    back, touched, read = threading.Event(), [], []
    monkeypatch.setattr(tabs, "_TOUCH_SECONDS", 0.01)
    real = tabs.file_ready_state
    monkeypatch.setattr(tabs, "_touch", lambda path: touched.append(path) or back.wait(HANG_TIMEOUT))
    monkeypatch.setattr(tabs, "file_ready_state", lambda text, *a, **k: read.append(text) or real(text, *a, **k))
    job.status = "cancelled"
    for _i in range(3):
        app.sync_transcribe_ready()
    assert touched == [str(media)] and read == []
    back.set()
    for thread in threading.enumerate():
        if thread.name == "ready-file-touch":
            thread.join(HANG_TIMEOUT)
    app.sync_transcribe_ready()
    assert read and set(read) == {str(media)}


def test_typing_a_path_on_a_dead_share_does_not_hold_the_window(app, tmp_path, monkeypatch) -> None:
    back, touched, read = threading.Event(), [], []
    real = tabs.file_ready_state
    monkeypatch.setattr(tabs, "_TOUCH_SECONDS", 0.01)
    monkeypatch.setattr(tabs, "_touch", lambda path: touched.append(path) or not back.wait(HANG_TIMEOUT))
    monkeypatch.setattr(tabs, "file_ready_state", lambda text, *a, **k: read.append(text) or real(text, *a, **k))
    for number in range(10):
        app.fv.set(str(tmp_path / f"{number}.mp3"))
        app.sync_transcribe_ready()
    assert read == [] and len(touched) == tabs._MAX_TOUCHES
    assert app.transcribe_ready_var.get() == ""
    back.set()
    for thread in threading.enumerate():
        if thread.name == "ready-file-touch":
            thread.join(HANG_TIMEOUT)
    monkeypatch.setattr(tabs, "_touch", lambda path: threading.Event().wait(0.1))  # slow, and not there
    app.sync_transcribe_ready()
    for thread in threading.enumerate():
        if thread.name == "ready-file-touch":
            thread.join(HANG_TIMEOUT)
    app.sync_transcribe_ready()
    assert app.transcribe_ready_var.get().startswith("File not found") and read == []
    app.fv.set("")
    assert app.transcribe_ready_var.get() == ""


def test_a_stand_in_without_a_queue_list_shows_nothing() -> None:
    """Window tests stub App attributes with functions; the line must not iterate one."""
    assert running_job_line("", lambda: None) == (None, "")  # type: ignore[arg-type]


def test_ready_line_probes_unlisted_media_off_the_tk_thread(app, tmp_path, monkeypatch):
    from core import watcher

    first = tmp_path / "notes.txt"
    second = tmp_path / "recording.amr"
    for path in (first, second):
        path.write_bytes(b"x")
    release_first = threading.Event()
    first_started = threading.Event()
    calls = []
    threads = []

    def probe(path):
        on_tk_thread = threading.current_thread() is threading.main_thread()
        calls.append((path, on_tk_thread))
        if path == str(first) and not on_tk_thread:
            first_started.set()
            release_first.wait(HANG_TIMEOUT)
        return path == str(second)

    real_start = threading.Thread.start

    def start(thread):
        if thread.name == "ready-line-probe":
            threads.append(thread)
        return real_start(thread)

    monkeypatch.setattr(watcher, "_ffprobe_has_audio", probe)
    monkeypatch.setattr(watcher, "cached_media_duration", lambda path: None)
    monkeypatch.setattr(threading.Thread, "start", start)
    try:
        app.fv.set(str(first))
        assert all(not on_tk for _, on_tk in calls)
        assert first_started.wait(HANG_TIMEOUT)
        app.fv.set(str(second))
        assert all(not on_tk for _, on_tk in calls)
    finally:
        release_first.set()
    for i in range(2):
        threads[i].join(timeout=HANG_TIMEOUT)
        assert not threads[i].is_alive()
        app.sync_transcribe_ready()
    assert app.transcribe_ready_var.get().startswith("Ready: recording.amr")
    app.fv.set(str(first))
    assert "not an audio or video file" in app.transcribe_ready_var.get()
    assert calls == [(str(first), False), (str(second), False)]


def test_ready_line_recovers_from_a_failed_probe_thread_launch(app, tmp_path, monkeypatch):
    from core import watcher

    first = tmp_path / "first.amr"
    second = tmp_path / "second.amr"
    for path in (first, second):
        path.write_bytes(b"x")
    attempts = []
    threads = []
    real_start = threading.Thread.start

    def start(thread):
        if thread.name == "ready-line-probe":
            attempts.append(thread.name)
            if len(attempts) == 1:
                raise RuntimeError("thread quota exhausted")
            threads.append(thread)
        return real_start(thread)

    monkeypatch.setattr(watcher, "_ffprobe_has_audio", lambda path: True)
    monkeypatch.setattr(watcher, "cached_media_duration", lambda path: None)
    monkeypatch.setattr(threading.Thread, "start", start)
    app.fv.set(str(first))
    app.fv.set(str(second))
    assert len(attempts) == 2
    threads[0].join(timeout=HANG_TIMEOUT)
    assert not threads[0].is_alive()
    app.sync_transcribe_ready()
    assert app.transcribe_ready_var.get().startswith("Ready: second.amr")


def _media(app, tmp_path, monkeypatch, name="talk.mp3") -> str:
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _p: None)
    media = tmp_path / name
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    return str(media)


def _button_shown(app) -> bool:
    return any("Transcribe" in text for text in _blue(app))


def test_another_time_range_or_a_translation_of_the_running_file_can_be_started(app, tmp_path, monkeypatch):
    media = _media(app, tmp_path, monkeypatch)
    app.queue.append(_task(media, progress=5))
    app.refresh()
    assert not _button_shown(app)
    app.transcribe_start_time_var.set("0:00:10")
    app.refresh()
    assert _button_shown(app) and app.transcribe_job_panel.winfo_manager()
    ranged = _task(media, status="waiting")
    ranged.clip_start = 10.0
    app.queue.append(ranged)
    app.refresh()
    assert not _button_shown(app)  # that one is in the queue now too
    app.transcribe_start_time_var.set("nonsense")
    app.refresh()
    assert _button_shown(app)  # the click says what is wrong
    app.transcribe_start_time_var.set("0:00:00")
    app.refresh()
    assert not _button_shown(app)
    monkeypatch.setattr(app, "_translate_unsupported_reason", lambda: "")
    app.app_config["translate_to_english"] = True
    app.refresh()
    assert _button_shown(app)


def test_cancel_stops_the_job_that_is_drawn_not_the_next_one(app, tmp_path, monkeypatch):
    first, second = _task(str(tmp_path / "a.mp3"), progress=99), _task(str(tmp_path / "b.mp3"), status="waiting")
    app.queue.extend([first, second])
    app.refresh()
    first.status, second.status = "finished", "running"  # between two draws
    app.transcribe_cancel_btn.invoke()
    assert (first.status, second.status) == ("finished", "running")


def test_progress_of_a_job_does_not_read_the_box_file(app, tmp_path, monkeypatch):
    calls: list[str] = []
    real = tabs.file_ready_state
    monkeypatch.setattr(tabs, "file_ready_state", lambda text, *a, **k: calls.append(text) or real(text, *a, **k))
    media = _media(app, tmp_path, monkeypatch)
    job = _task(media, progress=1)
    app.queue.append(job)
    app.refresh()
    calls.clear()
    for percent in (2, 3, 4):
        job.progress = percent
        app.refresh()
    assert calls == [] and float(app.transcribe_job_bar.cget("value")) == 4
    assert app.transcribe_job_var.get() == "Transcribing talk.mp3 — 4%"
    job.status = "finished"
    app.refresh()
    assert len(calls) == 1 and app.transcribe_ready_var.get().startswith("Ready: talk.mp3")


@pytest.mark.parametrize("options_open", [False, True])
def test_a_finished_job_leaves_the_page_alone_while_more_options_is_open(app, tmp_path, monkeypatch, options_open):
    scrolled: list = []
    monkeypatch.setattr(tabs, "scroll_into_view", scrolled.append)
    app.transcribe_more_options.set_open(options_open, remember=False)
    app.nb.select(app.t1)
    written = tmp_path / "talk.srt"
    written.write_text("1\n", encoding="utf-8")
    job = _task(str(tmp_path / "talk.mp3"), status="finished", progress=100)
    job.output_paths = [str(written)]
    app.show_last_result(job)
    app.update()
    assert bool(scrolled) is not options_open


def test_a_cancelled_file_offers_resume_where_it_was_started(app, tmp_path, monkeypatch) -> None:
    """Only the blue Transcribe stood there: it started from 0 and set the saved part aside."""
    media = _media(app, tmp_path, monkeypatch)
    job = _task(media, progress=23)
    app.queue.append(job)
    app.refresh()
    assert app.transcribe_cancel_btn.winfo_manager() and not app.transcribe_resume_btn.winfo_manager()
    job.status, job.cancelled = "cancelled", True
    app.refresh()
    assert not app.transcribe_job_panel.winfo_manager()  # the worker has not named its saved work yet
    job.resume_checkpoint_id = "a" * 32
    app.refresh()
    assert app.transcribe_job_panel.winfo_manager() and app.transcribe_job_var.get() == "talk.mp3: cancelled at 23%"
    assert app.transcribe_resume_btn.winfo_manager() and app.transcribe_resume_btn.cget("text") == "Resume"
    assert not app.transcribe_cancel_btn.winfo_manager() and not app.transcribe_job_bar.winfo_manager()
    assert _button_shown(app)  # starting anew stays possible
    resumed: list[object] = []
    monkeypatch.setattr(app, "resume_task", resumed.append)
    app.transcribe_resume_btn.invoke()
    assert resumed == [job]
    again = _task(media, progress=23)
    app.queue.append(again)
    app.refresh()
    assert app.transcribe_cancel_btn.winfo_manager() and not app.transcribe_resume_btn.winfo_manager()
    app.queue.remove(again)
    _media(app, tmp_path, monkeypatch, "other.mp3")
    app.refresh()
    assert not app.transcribe_job_panel.winfo_manager()


def test_yesterdays_result_is_there_after_a_restart(app, tmp_path, monkeypatch) -> None:
    """Next day the tab was empty: the transcript could only be found through its folder."""
    import time

    out = tmp_path / "talk.srt"
    out.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8")
    row = app.history.insert_transcription(str(tmp_path / "talk.mp3"), "tiny")
    app.history.finish_transcription(row, "finished", [str(out)], language="en")
    told: list[str] = []
    monkeypatch.setattr(app, "bell", lambda: told.append("bell"))
    monkeypatch.setattr(app, "log", told.append)
    app._look_for_last_result()
    until = time.monotonic() + HANG_TIMEOUT
    while not app.last_result_frame.winfo_manager() and time.monotonic() < until:
        app.update()
        time.sleep(0.01)
    assert app.last_result_frame.winfo_manager() == "grid" and app.last_result_open_btn is not None
    assert not told and app.queue == []
    assert [text.strip(" .…") for text in _blue(app)] == ["Browse files"]  # the next step is a new file


def test_the_running_job_says_why_it_is_slow(app, tmp_path, monkeypatch) -> None:
    from core import watcher

    monkeypatch.setattr(watcher, "cached_media_duration", lambda _p: None)
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"x" * 1024)
    app.fv.set(str(media))
    job = _task(str(media), progress=3, eta=11_700)
    app.queue.append(job)
    worker = {"id": 1, "task": job, "ready": False, "device": "cpu", "requested_device": "cuda", "downgraded": True}
    monkeypatch.setattr(app, "workers", [worker])
    app.refresh()
    assert app.transcribe_job_var.get().endswith("3%, about 3 h 15 min left")
    assert app.transcribe_slow_label.winfo_manager()
    order = app.transcribe_job_panel.pack_slaves()
    assert order.index(app.transcribe_slow_label) < order.index(app.transcribe_job_bar)
    worker.update(device="cuda", downgraded=False)
    app.refresh()
    assert not app.transcribe_slow_label.winfo_manager()
    worker.update(device="cpu", downgraded=True)
    app.refresh()
    assert app.transcribe_slow_label.winfo_manager()
    job.status = "error"
    app.refresh()
    assert not app.transcribe_slow_label.winfo_manager()


def test_the_bar_without_a_percentage_moves_only_where_it_is_seen(app, tmp_path, monkeypatch) -> None:
    # Each step draws the whole bar, which took up to 90 ms: on the hidden tab it kept the window busy.
    media = _media(app, tmp_path, monkeypatch)
    calls: list = []
    monkeypatch.setattr(app.transcribe_job_bar, "start", calls.append)
    monkeypatch.setattr(app.transcribe_job_bar, "stop", lambda: calls.append("stop"))
    seen = [False]
    monkeypatch.setattr(app.transcribe_job_bar, "winfo_viewable", lambda: seen[0])
    job = _task(media)
    app.queue.append(job)
    app.refresh()
    assert str(app.transcribe_job_bar.cget("mode")) == "indeterminate"
    assert [c for c in calls if c != "stop"] == []
    seen[0] = True
    app.refresh()
    app.refresh()
    assert calls[-1] == 250 and calls.count(250) == 1
    seen[0] = False
    app.refresh()
    assert calls[-1] == "stop"
    seen[0] = True
    app.refresh()
    job.progress = 1
    app.refresh()
    assert calls[-1] == "stop" and str(app.transcribe_job_bar.cget("mode")) == "determinate"
    assert (float(app.transcribe_job_bar.cget("value")), float(app.transcribe_job_bar.cget("maximum"))) == (1, 100)


def test_opening_stage_refresh(app, tmp_path, monkeypatch):
    job = _task(_media(app, tmp_path, monkeypatch, "می‌روم.mp3"))
    app.queue.append(job)
    for stage, expected in [("language", "Finding the language"), ("transcribe", "Listening for the first words")]:
        job.opening_stage = stage
        app.refresh()
        assert expected in app.transcribe_job_var.get()
        assert expected in app.tree.set(app.tree.get_children()[0], "status")
