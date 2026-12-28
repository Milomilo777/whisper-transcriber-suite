"""File input: pasted paths, files passed at launch, the watched folder, the window position.

* "Copy as path" in Explorer quotes the path; a paste can bring spaces along.
* A file dropped on the shortcut and macOS's ``-psn_...`` argument used to stop the app
  with exit code 2 before any window appeared; the Explorer "Transcribe with" entry ran
  under pythonw with its output going nowhere.
* The watched folder queued half-copied files, macOS ``._`` sidecars and yt-dlp part
  files, and queued a file twice when a second event came during the model load.
* A window position saved on a monitor that is gone opened the window off-screen.
"""
from __future__ import annotations

import inspect
import io
import sys
import types
from typing import Any, Callable

import pytest

import gui
from app import app as app_mod
from app.app import App
from core import watcher as w
from tests.core.test_watcher import _Event, _install_fake_watchdog


class _Var:
    def __init__(self, value: str = "") -> None:
        self.value = value

    def get(self) -> str:
        return self.value

    def set(self, value: str) -> None:
        self.value = value


def _fake_app(**extra: Any) -> types.SimpleNamespace:
    logs: list[str] = []
    fake = types.SimpleNamespace(
        fv=_Var(), log=logs.append, logs=logs, queue=[], pb={},
        _run_input_check=lambda work, done: done(work()), _start_ran=True,
        grab_current=lambda: None, _closing=False,
        nb=types.SimpleNamespace(select=lambda *_: None), t1="t1", t2="t2",
        _ensure_transcribe_ready=lambda: True, _apply_task_options=lambda t: None,
        _confirm_english_only_model=lambda: True, _warn_english_only=lambda *a: None,
        refresh=lambda: None,
    )
    for key, value in extra.items():
        setattr(fake, key, value)
    fake._same_job_active = App._same_job_active.__get__(fake)
    return fake


# --- pasted paths -------------------------------------------------------------------


@pytest.fixture
def media(tmp_path) -> str:
    path = tmp_path / "my talk.mp4"
    path.write_bytes(b"x")
    return str(path)


@pytest.mark.parametrize("shape", [
    "{p}", '"{p}"', " {p}", "{p}  ", ' "{p}" ', "'{p}'", "{p}\n",
])
def test_add_queues_the_clean_path(media: str, shape: str, run_batch_checks_inline) -> None:
    fake = run_batch_checks_inline(_fake_app())
    fake.fv.set(shape.format(p=media))
    App.add(fake)  # type: ignore[arg-type]
    assert [t.file_path for t in fake.queue] == [media]


def test_add_accepts_a_file_uri(media: str, run_batch_checks_inline) -> None:
    from pathlib import Path

    fake = run_batch_checks_inline(_fake_app())
    fake.fv.set(Path(media).as_uri())
    App.add(fake)  # type: ignore[arg-type]
    assert [t.file_path for t in fake.queue] == [media]


def test_add_still_reports_a_missing_file(tmp_path) -> None:
    browsed: list[bool] = []
    fake = _fake_app(browse=lambda: browsed.append(True))
    fake.fv.set(f'"{tmp_path / "gone.mp4"}"')
    App.add(fake)  # type: ignore[arg-type]
    assert fake.queue == [] and fake.logs[-1].startswith("File not found")
    # The click opens the file picker instead of doing nothing visible (review, 2026-10-21).
    assert browsed == [True]


@pytest.fixture
def no_probe(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """ffprobe stand-in: only ``.amr`` files hold audio. Collects the error dialogs shown."""
    monkeypatch.setattr(w, "_ffprobe_has_audio", lambda path: path.endswith(".amr"))
    w._probe_cache.clear()
    shown: list[str] = []
    monkeypatch.setattr(app_mod, "show_error", lambda _m, title, *a, **k: shown.append(title))
    return shown


def test_add_refuses_a_file_that_is_not_media(tmp_path, no_probe: list[str]) -> None:
    readme = tmp_path / "README.md"
    readme.write_text("# notes", encoding="utf-8")
    fake = _fake_app()
    fake.fv.set(str(readme))
    App.add(fake)  # type: ignore[arg-type]
    assert fake.queue == []
    assert no_probe == ["Cannot transcribe this file"]
    assert "README.md is not an audio or video file" in fake.logs[-1]


def test_add_takes_audio_with_an_unlisted_extension(tmp_path, no_probe: list[str], run_batch_checks_inline) -> None:
    call = tmp_path / "call.amr"
    call.write_bytes(b"#!AMR\n")
    fake = run_batch_checks_inline(_fake_app())
    fake.fv.set(str(call))
    App.add(fake)  # type: ignore[arg-type]
    assert [t.file_path for t in fake.queue] == [str(call)] and no_probe == []


def test_the_ready_line_agrees_with_transcribe(tmp_path, no_probe: list[str]) -> None:
    from app.widgets.tabs import file_ready_state

    call = tmp_path / "call.amr"
    call.write_bytes(b"#!AMR\n")
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    assert file_ready_state(str(call))[0] == "file"
    assert file_ready_state(str(notes))[0] == "not_media"


@pytest.mark.parametrize("as_uri", [False, True])
def test_finder_open_takes_audio_with_an_unlisted_extension(
    tmp_path, no_probe: list[str], as_uri: bool,
) -> None:
    call = tmp_path / "phone call.amr"
    call.write_bytes(b"#!AMR\n")
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    fake = _fake_app(_bulk_enqueue=lambda paths: len(paths))
    App.open_paths(fake, [call.as_uri() if as_uri else str(call)], require_media=True)
    assert fake.fv.get() == str(call)
    fake = _fake_app(_bulk_enqueue=lambda paths: len(paths))
    App.open_paths(fake, [notes.as_uri() if as_uri else str(notes)], require_media=True)
    assert fake.fv.get() == ""


def test_bulk_enqueue_skips_files_that_are_not_media(
    tmp_path, media: str, no_probe: list[str], run_batch_checks_inline,
) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    fake = run_batch_checks_inline(_fake_app())
    App._bulk_enqueue(fake, [media, str(notes)])  # type: ignore[arg-type]
    assert [t.file_path for t in fake.queue] == [media]
    assert any("notes.txt" in line for line in fake.logs) and no_probe == []


def test_bulk_enqueue_skips_a_file_already_in_the_queue(tmp_path, media: str, no_probe: list[str],
                                                       run_batch_checks_inline) -> None:
    """Dropping several files while one of them is already queued or running added it a second
    time; the single-file path (add) already refused that."""
    from core.task import TranscriptionTask

    other = tmp_path / "other.mp4"
    other.write_bytes(b"x")
    fake = run_batch_checks_inline(_fake_app())
    running = TranscriptionTask(media)
    running.status = "running"
    fake.queue.append(running)

    App._bulk_enqueue(fake, [media, str(other)])  # type: ignore[arg-type]

    assert [t.file_path for t in fake.queue] == [media, str(other)]
    assert any("Already in the queue" in line and "my talk.mp4" in line for line in fake.logs)


def test_bulk_enqueue_says_so_when_nothing_is_media(tmp_path, no_probe: list[str],
                                                   run_batch_checks_inline) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    fake = run_batch_checks_inline(_fake_app())
    App._bulk_enqueue(fake, [str(notes)])  # type: ignore[arg-type]
    assert fake.queue == [] and no_probe == ["Cannot transcribe these files"]


@pytest.mark.parametrize("retain", [False, True])
def test_batch_names_inaccessible_files_even_when_others_work(
    tmp_path, media, no_probe, run_batch_checks_inline, retain,
):
    fake = run_batch_checks_inline(_fake_app())
    paths = [str(tmp_path / "gone.wav")] + ([media] if retain else [])
    App._bulk_enqueue(fake, paths)
    assert [t.file_path for t in fake.queue] == ([media] if retain else [])
    assert no_probe == ["Cannot transcribe these files"]
    assert any("gone.wav" in line for line in fake.logs)


def test_denied_listing_is_distinct_from_empty_folder(tmp_path, no_probe, monkeypatch):
    fake = _fake_app()
    App.open_paths(fake, [str(tmp_path)])
    assert "has no media files" in fake.logs[-1]
    fake.logs.clear()

    def deny(path):
        raise PermissionError("denied")

    monkeypatch.setattr(app_mod.os, "listdir", deny)
    App.open_paths(fake, [str(tmp_path)])
    assert no_probe == ["Cannot transcribe these files"]
    assert not any("has no media files" in line for line in fake.logs)


@pytest.mark.parametrize("closing", [False, True])
def test_finder_defers_probes_and_delivers_after_modal(tmp_path, monkeypatch, closing):
    checked, jobs, callbacks, batches = [], [], [], []
    paths = [str(tmp_path / name) for name in ("second.caf", "first.caf")]
    for name in paths:
        app_mod.Path(name).touch()
    monkeypatch.setattr(w, "is_transcribable", lambda path: checked.append(path) or True)
    fake = _fake_app(_run_input_check=lambda work, done: jobs.append((work, done)),
                     _bulk_enqueue=batches.append,
                     after=lambda ms, work: callbacks.append(work))
    App.open_paths(fake, paths, require_media=True)
    assert not checked
    work, done = jobs.pop()
    result = work()
    assert checked == paths and not batches
    fake._hub_setup_open = True
    done(result)
    assert not batches
    fake._closing = closing
    fake._hub_setup_open = False
    callbacks.pop()()
    assert batches == ([] if closing else [paths])


def test_the_queue_line_names_why_the_selected_job_failed() -> None:
    from app.widgets.tabs import queue_failure_line

    failed = types.SimpleNamespace(status="error", error_reason="README.md could not be read.")
    done = types.SimpleNamespace(status="finished", error_reason="")
    assert queue_failure_line([failed]) == "README.md could not be read."
    assert queue_failure_line([done]) == ""
    assert queue_failure_line([failed, done]) == "", "several rows: no single reason"
    assert queue_failure_line([]) == ""
    assert "no reason was recorded" in queue_failure_line(
        [types.SimpleNamespace(status="error", error_reason="")])


def test_clean_pasted_path_leaves_inner_quotes_alone() -> None:
    assert app_mod._clean_pasted_path('a "b" c') == 'a "b" c'
    assert app_mod._clean_pasted_path('"') == '"'
    assert app_mod._clean_pasted_path("https://x.test/v") == "https://x.test/v"


# --- launch arguments -----------------------------------------------------------------


@pytest.mark.parametrize(("argv", "cli", "files"), [
    ([], [], []),
    ([""], [""], []),
    (["-psn_0_12345"], [], []),
    (["{a}"], [], ["{a}"]),
    (["{a}", "{b}"], [], ["{a}", "{b}"]),
    (["-psn_0_1", "{a}"], [], ["{a}"]),
    (["transcribe", "{a}"], ["transcribe", "{a}"], []),
    (["serve", "--port", "0"], ["serve", "--port", "0"], []),
    (["--help"], ["--help"], []),
    # A mistyped subcommand still reaches the parser (usage error, exit 2).
    (["transcibe", "{a}"], ["transcibe", "{a}"], []),
    (["Serve"], ["Serve"], []),
    (["{a}", "--model", "tiny"], ["{a}", "--model", "tiny"], []),
])
def test_split_launch_args(tmp_path, argv: list[str], cli: list[str], files: list[str]) -> None:
    names = {"a": str(tmp_path / "My Video.mp4"), "b": str(tmp_path / "b.mp3")}
    for path in names.values():
        open(path, "wb").close()

    def fill(items: list[str]) -> list[str]:
        return [item.format(**names) for item in items]

    assert gui._split_launch_args(fill(argv)) == (fill(cli), fill(files))


@pytest.mark.parametrize("image,owd", [(True, "caller"), (False, "caller"), (True, "relative"), (True, "")])
def test_launch_resolves_files_before_handoff_and_first_window(tmp_path, monkeypatch, image, owd):
    import app
    from core import second_start

    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APPIMAGE", raising=False)
    if image:
        monkeypatch.setenv("APPIMAGE", "/opt/App.AppImage")
    monkeypatch.setenv("OWD", str(caller) if owd == "caller" else owd)
    base = caller if image and owd == "caller" else tmp_path
    names = ["گفت‌وگو 1.wav", "中文.mp3", str(tmp_path / "absolute.wav")]
    for name in names:
        (base / name).touch()
    monkeypatch.setattr(gui, "sys", types.SimpleNamespace(platform="linux", argv=["gui.py", *names]))
    monkeypatch.setattr(gui, "_gui_ran", False)
    monkeypatch.setattr(gui, "_tkinter_ready", lambda: True)
    monkeypatch.setattr(gui, "_hold_app_mutex", lambda: None)
    seen = []
    monkeypatch.setattr(second_start, "hand_over", seen.append)
    monkeypatch.setattr(app, "run", seen.append)
    assert gui._run_frontend(False) == 0
    expected = [str(base / name) for name in names]
    assert seen == [expected, expected]
    assert gui._split_launch_args(["transcribe", names[0]]) == (["transcribe", names[0]], [])


@pytest.mark.skipif(sys.platform != "win32", reason="drive-relative paths")
@pytest.mark.parametrize("path", [r"\audio\sound.wav", "/audio/sound.wav"])
def test_windows_launch_includes_the_current_drive(path, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert gui._launch_path(path) == tmp_path.drive + r"\audio\sound.wav"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlink traversal")
def test_launch_preserves_parent_after_a_directory_symlink(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APPIMAGE", raising=False)
    (tmp_path / "other/sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to("other/sub")
    (tmp_path / "other/voice.wav").write_bytes(b"selected")
    (tmp_path / "voice.wav").write_bytes(b"different")
    path = gui._launch_path("link/../voice.wav")
    assert Path(path).is_absolute()
    assert Path(path).read_bytes() == b"selected"


def test_subcommand_list_matches_the_parser() -> None:
    parser = gui._build_argparser()
    sub = next(a for a in parser._actions if a.dest == "command")
    assert set(gui._SUBCOMMANDS) == set(sub.choices or ())  # type: ignore[arg-type]


@pytest.mark.parametrize("argv", [["-psn_0_12345"], ["{media}"]])
def test_main_launches_the_window_instead_of_exiting(
    monkeypatch: pytest.MonkeyPatch, media: str, argv: list[str],
) -> None:
    import app as app_pkg

    argv = [a.format(media=media) for a in argv]
    launched: list[Any] = []
    monkeypatch.setattr(app_pkg, "run", lambda open_paths=None: launched.append(open_paths))
    monkeypatch.setattr(sys, "argv", ["gui.py", *argv])
    assert gui.main() == 0
    files = [a for a in argv if not a.startswith("-psn_")]
    assert launched == [files or None]


def test_cli_output_goes_to_a_log_without_a_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    import core.config as config_mod

    monkeypatch.setattr(config_mod, "user_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    path = gui._log_missing_stdio("transcribe")
    try:
        assert path is not None
        print("progress line")
        print("error line", file=sys.stderr)
    finally:
        assert sys.stdout is not None
        sys.stdout.close()
    with open(path, encoding="utf-8") as f:
        body = f.read()
    assert "transcribe" in body and "progress line" in body and "error line" in body


def test_cli_without_a_log_folder_still_runs(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import core.config as config_mod

    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    monkeypatch.setattr(config_mod, "user_log_dir", lambda: blocker / "logs")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert gui._log_missing_stdio("transcribe") is None


def test_cli_with_a_console_writes_no_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    assert gui._log_missing_stdio("transcribe") is None


def test_open_paths_picks_a_single_file(media: str) -> None:
    fake = _fake_app(_bulk_enqueue=lambda paths: len(paths))
    App.open_paths(fake, [media])  # type: ignore[arg-type]
    assert fake.fv.get() == media


def test_open_paths_reports_a_missing_file(tmp_path) -> None:
    fake = _fake_app(_bulk_enqueue=lambda paths: len(paths))
    App.open_paths(fake, [str(tmp_path / "gone.mp4")])  # type: ignore[arg-type]
    assert fake.fv.get() == "" and "Ignored 1" in fake.logs[-1]


# --- watched folder -----------------------------------------------------------------------


@pytest.mark.parametrize("name", [
    "clip.f137.mp4", "clip.f251.webm", "clip.f251-drc.webm", "clip.f18.mp4", "clip.fhls-1080p.mp4",
    "clip.fdash-720p.mp4", "clip.temp.mp4", "Clip.F137.MP4",
])
def test_ytdlp_part_files_are_intermediates(name: str) -> None:
    assert w.is_download_intermediate(name)


@pytest.mark.parametrize("name", [
    "clip.mp4", "my.final.mp4", "song.feat.mp3", "talk.f.mp4", "f137.mp4", "a.fun-day.mp4",
    "Lecture.f1.mp3", "My.Talk.f2.mkv",
])
def test_ordinary_names_are_not_intermediates(name: str) -> None:
    assert not w.is_download_intermediate(name)


def test_appledouble_files_are_not_media() -> None:
    assert not w.is_media_file("._clip.mp4")
    assert w.is_media_file("clip.mp4")


def test_watcher_skips_sidecars_and_part_files(monkeypatch, tmp_path) -> None:
    instances = _install_fake_watchdog(monkeypatch, w)
    got: list[str] = []
    fw = w.FolderWatcher(str(tmp_path), got.append)
    fw.start()
    handler = instances[-1].handler
    recordings = ("clip.f137.mp4", "clip.temp.mp4", "clip.mp4", "درس.f12.wav", "درس.temp.wav",
                  ".burn-abcdefgh.mp4")
    for name in ("._clip.mp4", "clip.f137.mp4.part", "clip.temp.mp4.part-Frag2", "clip.mp4.ytdl",
                 *recordings):
        (tmp_path / name).write_bytes(b"media")
        handler.on_created(_Event(src_path=str(tmp_path / name)))
    fw.stop()
    assert got == [str(tmp_path / name) for name in recordings]


def test_stability_needs_two_unchanged_checks() -> None:
    step = app_mod._watch_stability_step
    assert step((10, 1), (20, 2), 0) == ("wait", 0)
    assert step((20, 2), (20, 2), 0) == ("wait", 1)
    assert step((20, 2), (20, 2), 1) == ("ready", 2)
    # Same size but a newer modification time: still being written.
    assert step((20, 2), (20, 3), 1) == ("wait", 0)


def test_an_empty_file_is_dropped_after_a_long_wait() -> None:
    step = app_mod._watch_stability_step
    assert step((0, 1), (0, 1), 1)[0] == "wait"
    last = app_mod._WATCH_EMPTY_CHECKS - 1
    assert step((0, 1), (0, 1), last) == ("empty", app_mod._WATCH_EMPTY_CHECKS)


class _After:
    """Collects after() callbacks so a test runs them by hand."""

    def __init__(self) -> None:
        self.pending: dict[str, Callable[[], None]] = {}
        self._n = 0

    def after(self, _ms: int, fn: Callable[[], None]) -> str:
        self._n += 1
        aid = f"after#{self._n}"
        self.pending[aid] = fn
        return aid

    def after_cancel(self, aid: str) -> None:
        self.pending.pop(aid, None)

    def run_all(self) -> None:
        while self.pending:
            aid = next(iter(self.pending))
            self.pending.pop(aid)()


def _watch_app(ready_callbacks: list[Callable[[], None]]) -> tuple[types.SimpleNamespace, _After]:
    timer = _After()
    fake = _fake_app(
        _closing=False, _watched_after_ids={}, _watched_pending=set(),
        app_config={}, _selected_transcribe_language=lambda: None,
        after=timer.after, after_cancel=timer.after_cancel,
        _when_worker_ready=lambda on_ready, **_k: ready_callbacks.append(on_ready),
    )
    fake._active_dup_in_queue = lambda p: App._active_dup_in_queue(fake, p)  # type: ignore[arg-type]
    return fake, timer


def test_second_event_during_model_load_queues_once(media: str) -> None:
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    timer.run_all()
    assert len(ready) == 1
    # Windows fires another event for the same file while the model loads.
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    timer.run_all()
    for on_ready in ready:
        on_ready()
    assert [t.file_path for t in fake.queue] == [media]
    assert fake._watched_pending == set()


def test_a_file_removed_during_the_model_load_is_not_queued(media: str) -> None:
    import os

    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    timer.run_all()
    os.remove(media)
    ready[0]()
    assert fake.queue == [] and "moved or deleted" in fake.logs[-1]


def test_a_file_written_again_during_the_model_load_waits_again(media: str) -> None:
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    fake._enqueue_watched_file = lambda p: App._enqueue_watched_file(fake, p)  # type: ignore[arg-type]
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    timer.run_all()
    with open(media, "ab") as f:
        f.write(b"resumed copy")
    ready.pop()()
    assert fake.queue == [] and timer.pending, "queued a file still being written"
    timer.run_all()
    ready.pop()()
    assert [t.file_path for t in fake.queue] == [media]


def test_a_worker_start_failure_does_not_block_the_file(media: str) -> None:
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)

    def fail(*_a: Any, **_k: Any) -> None:
        raise OSError("spawn failed")

    fake._when_worker_ready = fail
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    with pytest.raises(OSError):
        timer.run_all()
    assert fake._watched_pending == set()
    fake._when_worker_ready = lambda on_ready, **_k: ready.append(on_ready)
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    timer.run_all()
    ready[0]()
    assert [t.file_path for t in fake.queue] == [media]


def test_a_growing_file_waits_until_it_stops(media: str) -> None:
    ready: list[Callable[[], None]] = []
    fake, timer = _watch_app(ready)
    App._enqueue_watched_file(fake, media)  # type: ignore[arg-type]
    for _ in range(3):
        with open(media, "ab") as f:
            f.write(b"more")
        aid, fn = timer.pending.popitem()
        fn()
        assert ready == [], "queued while the file was still growing"
    timer.run_all()
    assert len(ready) == 1


# --- window position -------------------------------------------------------------------------


def _one_monitor(x: int, y: int) -> bool:
    return 0 <= x < 1920 and 0 <= y < 1080


@pytest.mark.parametrize(("geom", "visible"), [
    ("1200x800+100+50", True),
    ("1200x800+-2500+100", False),
    ("1200x800+2000+100", False),
    ("1200x800+100+-900", False),
    ("1200x800+-500+100", True),
    ("1200x800", True),
    ("garbage", True),
])
def test_saved_geometry_visibility(geom: str, visible: bool) -> None:
    assert app_mod._saved_geometry_visible(geom, _one_monitor) is visible


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows for its monitors")
def test_point_check_asks_windows() -> None:
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    assert app_mod._point_on_a_monitor(left + 5, top + 5) or app_mod._point_on_a_monitor(10, 10)
    assert not app_mod._point_on_a_monitor(left + width + 5000, top + height + 5000)

def test_the_duplicate_check_skips_finished_rows_without_touching_the_disk(
    monkeypatch: pytest.MonkeyPatch, media: str
) -> None:
    """Finished / cancelled / error rows cost no filesystem call; a pending one is
    still compared, and a same-path pending row is still a duplicate."""
    asked: list[str] = []

    def _spy(a: str, b: str) -> bool:
        asked.append(a)
        return a == b

    monkeypatch.setattr(app_mod, "_same_file", _spy)
    rows = [types.SimpleNamespace(file_path=f"old{i}.mp4", status=status)
            for i, status in enumerate(("finished", "cancelled", "error"))]
    fake = _fake_app(queue=rows + [types.SimpleNamespace(file_path="busy.mp4", status="waiting")])

    assert App._active_dup_in_queue(fake, media) is False  # type: ignore[arg-type]
    assert len(asked) == 1 and asked[0].endswith("busy.mp4")

    fake.queue.append(types.SimpleNamespace(file_path=media, status="running"))
    assert App._active_dup_in_queue(fake, media) is True  # type: ignore[arg-type]


# --- the ready line beside the Transcribe button (click-through test, 2026-10-21) ------


def test_ready_state_names_the_file_and_its_size(media: str) -> None:
    from app.widgets.tabs import file_ready_state

    kind, line = file_ready_state(f'"{media}"')
    assert kind == "file" and "my talk.mp4" in line and "1 B" in line


def test_ready_state_for_a_link_a_missing_file_and_nothing(tmp_path) -> None:
    from app.widgets.tabs import file_ready_state

    assert file_ready_state("https://example.com/v")[0] == "link"
    assert file_ready_state(str(tmp_path / "gone.mp4"))[0] == "missing"
    assert file_ready_state(str(tmp_path))[0] == "missing"  # a folder is not a file
    assert file_ready_state("   ") == ("empty", "")


def test_transcribe_with_an_empty_box_opens_browse() -> None:
    opened: list[bool] = []
    fake = _fake_app(browse=lambda: opened.append(True))
    App.add(fake)  # type: ignore[arg-type]
    assert opened == [True] and fake.queue == []


def test_ready_state_refuses_a_file_that_is_not_audio_or_video(tmp_path, no_probe: list[str]) -> None:
    # Click-through test 2026-10-21: README.md showed a green "Ready" line and a blue button.
    # ffprobe's "no audio" answer is stubbed (no_probe): a test machine may have no ffprobe,
    # and a file ffprobe cannot check is accepted on purpose.
    from app.widgets.tabs import file_ready_state

    readme = tmp_path / "README.md"
    readme.write_text("# notes", encoding="utf-8")
    kind, line = file_ready_state(str(readme))
    assert kind == "not_media" and "README.md" in line and "not an audio or video file" in line
    clip = tmp_path / "Clip.MP3"
    clip.write_bytes(b"x")
    assert file_ready_state(str(clip))[0] == "file"  # extensions in any case


def test_browse_offers_audio_and_video_first(monkeypatch) -> None:
    from core.media_types import MEDIA_EXTENSIONS

    seen: dict = {}

    def fake_ask(**kwargs):
        seen.update(kwargs)
        return ()

    monkeypatch.setattr("app.app.filedialog.askopenfilenames", fake_ask)
    fake = _fake_app()
    App.browse(fake)  # type: ignore[arg-type]
    (label, patterns), last = seen["filetypes"][0], seen["filetypes"][-1]
    assert patterns.split() == ["*" + ext for ext in MEDIA_EXTENSIONS]
    assert last[1] == "*.*"  # anything else stays one choice away


def test_a_finished_job_leaves_the_user_on_their_tab() -> None:
    """No jump to the Transcribe tab when a job ends, not even from the Queue: a user who had
    just clicked a Queue row found the tab gone (deep review, 2026-10-21). The notification and
    the Last result card say that it finished."""
    assert not hasattr(app_mod, "return_to_transcribe_tab")
    assert ".nb.select" not in inspect.getsource(App.show_last_result)


@pytest.mark.parametrize("answer", [True, False])
def test_browse_with_several_files_asks_once_before_queueing(monkeypatch, tmp_path, answer: bool) -> None:
    """Several files picked with Browse started every one at once, without a word (deep review,
    2026-10-21): one question first, and No queues nothing."""
    picked = [str(tmp_path / f"part{i}.mp3") for i in range(3)]
    asked: list[str] = []
    queued: list[list[str]] = []
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **_kw: tuple(picked))
    monkeypatch.setattr("app.app.messagebox.askyesno",
                        lambda title, message, **_kw: asked.append(message) or answer)
    fake = _fake_app(_bulk_enqueue=lambda paths: queued.append(paths) or len(paths))
    App.browse(fake)  # type: ignore[arg-type]
    assert asked == ["Add 3 files to the queue? Each one becomes its own transcription job."]
    assert queued == ([picked] if answer else [])


def test_browse_with_one_file_asks_nothing(monkeypatch, tmp_path) -> None:
    one = str(tmp_path / "talk.mp3")
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **_kw: (one,))
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *a, **k: pytest.fail("asked"))
    monkeypatch.setattr("app.app._show_file_in_box", lambda app, path: app.fv.set(path))
    fake = _fake_app()
    App.browse(fake)  # type: ignore[arg-type]
    assert fake.fv.get() == one


# --- a path Windows cannot open -----------------------------------------------------


@pytest.fixture
def long_paths_off(monkeypatch: pytest.MonkeyPatch) -> str:
    """A Windows PC with long paths off, on any system: 260 characters and more need the
    extended form. Returns a folder of 230 characters."""
    folder = "C:\\" + "x" * 226
    exists = lambda path: len(path) < 260 or path.startswith("\\\\?\\")  # noqa: E731
    monkeypatch.setattr("core.paths.windows_io_path", lambda path: "\\\\?\\" + path if len(path) >= 248 else path)
    monkeypatch.setattr("os.path.isfile", lambda path: exists(str(path)) and str(path).endswith(".wav"))
    monkeypatch.setattr("os.path.isdir", lambda path: exists(str(path)) and not str(path).endswith((".wav", "gone")))
    monkeypatch.setattr("os.path.exists", lambda path: exists(str(path)) and not str(path).endswith("gone"))
    return folder


REASON = "The path is too long. Move the file or folder, or shorten its name."


@pytest.mark.parametrize("name", ["a" * 40 + ".wav", "گفتگوی خیلی طولانی " * 3 + ".wav", "b" * 60])
def test_a_path_windows_cannot_open_names_the_reason_first(long_paths_off: str, name: str) -> None:
    fake = _fake_app(_bulk_enqueue=len)
    path = long_paths_off + "\\" + name
    App.open_paths(fake, [path])
    assert fake.fv.get() == "" and len(fake.logs) == 1
    line = fake.logs[0]
    assert line.person.startswith(REASON) and len(line.person) < len(REASON) + 60
    assert path in line


def test_the_long_names_in_a_dropped_folder_are_not_passed_over(long_paths_off: str, monkeypatch) -> None:
    names = ["short.wav", "long" * 10 + ".wav", "notes.txt"]
    monkeypatch.setattr("os.listdir", lambda _folder: names)
    queued: list[Any] = []
    fake = _fake_app(_bulk_enqueue=queued.extend)
    App.open_paths(fake, [long_paths_off])
    assert fake.fv.get().endswith("short.wav") and not queued
    assert [line.person for line in fake.logs if str(getattr(line, "person", "")).startswith(REASON)]


def test_a_path_that_does_not_exist_is_not_called_too_long(long_paths_off: str) -> None:
    from app.widgets.tabs import file_ready_state

    gone = long_paths_off + "\\" + "c" * 60 + "gone"
    fake = _fake_app(_bulk_enqueue=len)
    App.open_paths(fake, [gone])
    assert "too long" not in fake.logs[0].person
    assert "File not found" in file_ready_state(gone)[1]
    assert file_ready_state(long_paths_off + "\\" + "d" * 60 + ".wav") == ("missing", REASON)


@pytest.mark.parametrize("others", [False, True])
def test_choosing_several_files_names_a_path_that_is_too_long(
    long_paths_off: str, monkeypatch, run_batch_checks_inline, others: bool,
) -> None:
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(app_mod, "show_error", lambda _m, title, text, **k: shown.append((text, k["detail"])))
    fake = run_batch_checks_inline(_fake_app())
    batches: list[Any] = []
    fake._check_task_destinations = lambda tasks, _go: batches.append([t.file_path for t in tasks])
    long = [long_paths_off + "\\" + letter * 60 + ".wav" for letter in "ab"]
    short, gone = long_paths_off + "\\ok.wav", long_paths_off + "\\gone"
    App._bulk_enqueue(fake, [*long, *([short, gone] if others else [])])
    assert batches == ([[short]] if others else [])
    assert shown[-1][0].startswith(REASON) and shown[-1][1] == "\n".join(long)
    assert [detail for _text, detail in shown[:-1]] == ([gone] if others else [])
    assert any(all(path in line for path in long) for line in fake.logs)


def test_stable_watched_files_keep_arrival_order_during_load(tmp_path):
    ready = []
    app, timer = _watch_app(ready)
    paths = [str(tmp_path / name) for name in ("a.wav", "صوت.wav", "c.wav")]
    for path in paths:
        with open(path, "wb") as stream:
            stream.write(b"media")
        App._enqueue_watched_file(app, path)
        timer.run_all()
    assert len(ready) == 1
    for callback in reversed(ready):
        callback()
    assert [t.file_path for t in app.queue] == paths


@pytest.mark.parametrize("attrs", [0x1000, 0x400000, 0x40000])
def test_windows_may_fetch_an_online_only_recording(tmp_path, monkeypatch, attrs):
    import os
    path = tmp_path / "درس‌یک.wav"
    path.touch()
    original = os.stat

    def metadata(p, *args, **kwargs):
        result = original(p, *args, **kwargs)
        if str(p) == str(path):
            return types.SimpleNamespace(st_mode=result.st_mode, st_size=9, st_mtime_ns=0,
                                         st_file_attributes=attrs, st_mtime=0)
        return result

    monkeypatch.setattr(os, "stat", metadata)
    assert not app_mod._cloud_placeholder(str(path))


@pytest.mark.parametrize("name", [".录音.wav.icloud", "درس‌یک.wav.icloud"])
def test_cloud_placeholder(tmp_path, monkeypatch, name):
    from app.widgets.tabs import file_ready_state
    path = tmp_path / name
    path.touch()
    monkeypatch.setattr(w, "is_transcribable", lambda p: p.endswith(".wav"))
    messages = []
    monkeypatch.setattr(app_mod, "show_error", lambda parent, title, text: messages.append(text))
    app = _fake_app()
    app.fv.set(str(path))
    app._apply_task_options = lambda t: False
    assert "download" in file_ready_state(str(path))[1].lower()
    App.add(app)
    assert "try again" in messages[0]


def test_cloud_batch(tmp_path, media, run_batch_checks_inline, monkeypatch):
    placeholder = tmp_path / "گفت‌وگو.wav.icloud"
    placeholder.touch()
    fake = run_batch_checks_inline(_fake_app())
    monkeypatch.setattr(w, "is_transcribable", lambda p: p == media)
    App._bulk_enqueue(fake, [str(placeholder), media])
    assert [t.file_path for t in fake.queue] == [media]
    assert any("download" in getattr(line, "person", "").lower() for line in fake.logs)
