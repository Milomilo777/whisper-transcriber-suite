"""The Queue offers a finished job's result as buttons: "Open transcript", "Open output folder".

Before, a finished row opened its result only by right-click or double-click, and the
double-click opened the SOURCE folder even when the transcript was written elsewhere
(screenshot review, 2026-10-21). Windowless: fakes stand in for Tk.
"""
from __future__ import annotations

import types
from typing import Any, cast

from app.app import App
from app.widgets.tabs import can_resume, queue_result_task


def _task(status: str, tmp_path=None, out_dir=None, json: bool = False) -> types.SimpleNamespace:
    outputs = []
    if out_dir is not None:
        out_dir.mkdir(exist_ok=True)
        out = out_dir / "talk.srt"
        out.write_text("1\n", encoding="utf-8")
        outputs.append(str(out))
        if json:
            transcript = out_dir / "talk.json"
            transcript.write_text("{}", encoding="utf-8")
            outputs.append(str(transcript))
    src = str(tmp_path / "talk.mp3") if tmp_path is not None else "talk.mp3"
    return types.SimpleNamespace(
        status=status, file_path=src, output_paths=outputs, language="", detected_language="en",
    )


class _Button:
    def __init__(self) -> None:
        self.shown = False
        self.text = "Open output folder"

    def winfo_manager(self) -> str:
        return "pack" if self.shown else ""

    def pack(self, **_kw) -> None:
        self.shown = True

    def pack_forget(self) -> None:
        self.shown = False

    def cget(self, _key: str) -> str:
        return self.text

    def configure(self, text: str) -> None:
        self.text = text


def _fake_app(selected: list) -> types.SimpleNamespace:
    calls: list = []
    fake = types.SimpleNamespace(
        queue_action_buttons={"remove": _Button()}, queue_result_buttons={"view": _Button(), "folder": _Button()},
        _selected_tasks=lambda: selected, _task_has_checkpoint=lambda _t: False,
        _sync_queue_failure_line=lambda: None, _sync_queue_details=lambda: None, calls=calls,
        _open_folder=lambda folder, select=None: calls.append(("folder", folder, select)),
        _task_json_output=lambda t: "talk.json",
        open_transcript_viewer_for=lambda *a, allow_guess, output_paths: calls.append(
            ("view",) + a + (allow_guess, output_paths,)),
    )
    for name in ("_update_queue_action_bar", "_action_bar_view_transcript", "_action_bar_open_folder",
                 "_open_task_output_folder"):
        setattr(fake, name, getattr(App, name).__get__(fake))
    return fake


def test_only_one_finished_row_has_a_result() -> None:
    done = _task("finished")
    assert queue_result_task([done]) is done
    assert queue_result_task([]) is None
    assert queue_result_task([_task("error")]) is None
    assert queue_result_task([_task("running")]) is None
    assert queue_result_task([done, _task("finished")]) is None


def test_the_buttons_follow_the_selection(tmp_path) -> None:
    fake = _fake_app([_task("finished", tmp_path, out_dir=tmp_path / "out", json=True)])
    fake._update_queue_action_bar()
    assert [b.shown for b in fake.queue_result_buttons.values()] == [True, True]
    fake._selected_tasks = lambda: [_task("cancelled")]
    fake._update_queue_action_bar()
    assert [b.shown for b in fake.queue_result_buttons.values()] == [False, False]


class _StateButton(_Button):
    disabled = False

    def instate(self, _spec) -> bool:
        return self.disabled

    def state(self, spec) -> None:
        self.disabled = spec == ["disabled"]


def test_resume_waits_grey_while_the_worker_saves() -> None:
    task = _task("cancelled")
    fake = _fake_app([task])
    fake.queue_action_buttons = {"resume": _StateButton(), "rerun": _StateButton()}
    fake._task_has_checkpoint = can_resume
    fake.workers = [{"task": None}, {"task": task}]
    resume = fake.queue_action_buttons["resume"]
    fake._update_queue_action_bar()
    assert resume.shown and resume.disabled
    task.resume_checkpoint_id = "abc"
    fake._update_queue_action_bar()
    assert resume.shown and not resume.disabled
    task.resume_checkpoint_id, fake.workers[1]["task"] = "", None  # it ended and saved nothing
    fake._update_queue_action_bar()
    assert not resume.shown and fake.queue_action_buttons["rerun"].shown


def test_view_transcript_opens_the_viewer() -> None:
    fake = _fake_app([_task("finished")])
    fake._action_bar_view_transcript()
    assert fake.calls == [("view", "talk.mp3", "talk.json", "en", False, [])]


def test_open_folder_opens_where_the_transcript_is(tmp_path) -> None:
    task = _task("finished", tmp_path, out_dir=tmp_path / "outputs")
    fake = _fake_app([task])
    fake._action_bar_open_folder()
    assert fake.calls == [("folder", str(tmp_path / "outputs"), str(tmp_path / "outputs" / "talk.srt"))]


def test_double_click_opens_the_output_folder_too(tmp_path) -> None:
    task = _task("finished", tmp_path, out_dir=tmp_path / "outputs")
    fake = _fake_app([])
    fake.tree = types.SimpleNamespace(identify_row=lambda _y: "I0")
    fake.row_map = {"I0": task}
    App.queue_row_double_click(fake, types.SimpleNamespace(y=5))  # type: ignore[arg-type]
    assert fake.calls == [("folder", str(tmp_path / "outputs"), str(tmp_path / "outputs" / "talk.srt"))]


def _double_click(task) -> types.SimpleNamespace:
    fake = _fake_app([])
    fake.tree = types.SimpleNamespace(identify_row=lambda _y: "I0")
    fake.row_map = {"I0": task}
    App.queue_row_double_click(fake, types.SimpleNamespace(y=5))  # type: ignore[arg-type]
    return fake


def test_double_click_opens_the_transcript_when_there_is_one(tmp_path) -> None:
    """The folder made the user find and open the file themselves (deep review, 2026-10-21)."""
    task = _task("finished", tmp_path, out_dir=tmp_path / "outputs", json=True)
    assert _double_click(task).calls == [("view", task.file_path, "talk.json", "en", False, task.output_paths)]


def test_double_click_without_speech_opens_the_folder(tmp_path) -> None:
    task = _task("finished", tmp_path, out_dir=tmp_path / "outputs", json=True)
    task.no_speech = True
    assert _double_click(task).calls[0][0] == "folder"


def test_nothing_happens_without_a_finished_row() -> None:
    fake = _fake_app([_task("error")])
    fake._action_bar_view_transcript()
    fake._action_bar_open_folder()
    assert fake.calls == []


def test_view_needs_a_transcript_json(tmp_path) -> None:
    """Without one the viewer asks the user to pick a .json by hand (review, 2026-10-21)."""
    fake = _fake_app([_task("finished", tmp_path, out_dir=tmp_path / "out")])  # .srt only
    fake._update_queue_action_bar()
    assert fake.queue_result_buttons["view"].shown is False
    assert fake.queue_result_buttons["folder"].shown is True


def test_a_hint_stands_in_for_the_buttons_until_a_row_is_selected() -> None:
    """Buttons with no reason (code review, 2026-10-21)."""
    class _Hint:
        def __init__(self) -> None:
            self.shown = True

        def winfo_manager(self) -> str:
            return "pack" if self.shown else ""

        def pack_forget(self) -> None:
            self.shown = False

        def pack(self, **_kw) -> None:
            self.shown = True

    fake = _fake_app([_task("finished")])
    fake.queue_select_hint = _Hint()
    fake._update_queue_action_bar()
    assert fake.queue_select_hint.shown is False
    fake._selected_tasks = lambda: []
    fake._update_queue_action_bar()
    assert fake.queue_select_hint.shown is True


def test_a_job_with_no_speech_has_no_transcript_to_view(tmp_path) -> None:
    """Its files are empty: the card hides Open transcript, and the Queue kept it enabled
    (round-3 screenshot critique, Gemini Argon, 2026-10-21)."""
    task = _task("finished", tmp_path, tmp_path / "out", json=True)
    task.no_speech = True
    fake = _fake_app([task])
    fake._update_queue_action_bar()
    assert fake.queue_result_buttons["view"].shown is False
    assert fake.queue_result_buttons["folder"].shown is True


class _Menu:
    labels: list[str] = []

    def __init__(self, *_a, **_k) -> None:
        _Menu.labels = []

    def add_command(self, label: str, **_k) -> None:
        _Menu.labels.append(label)

    def add_separator(self) -> None:
        pass

    def tk_popup(self, *_a) -> None:
        pass


def test_a_cancelled_job_offers_resume_only_with_its_own_checkpoint(monkeypatch) -> None:
    """Cancel says that it saves a checkpoint; without Resume a person who cancelled by mistake
    lost the work. A cancelled job without one keeps only Re-run."""
    import app.app as app_mod

    monkeypatch.setattr(app_mod.tk, "Menu", _Menu)
    saved, nothing_saved = _task("cancelled"), _task("cancelled")
    saved.resume_checkpoint_id = "1" * 32
    fake = _fake_app([saved, nothing_saved])
    fake._task_has_checkpoint = lambda t: App._task_has_checkpoint(fake, t)
    fake._resumable_tasks = lambda ts: App._resumable_tasks(fake, ts)
    App._bulk_task_menu(fake, [nothing_saved, nothing_saved], cast(Any, types.SimpleNamespace(x_root=0, y_root=0)))
    assert not any(label.startswith("Resume") for label in _Menu.labels)
    App._bulk_task_menu(fake, [saved, nothing_saved], cast(Any, types.SimpleNamespace(x_root=0, y_root=0)))
    assert any(label.startswith("Re-run selected") for label in _Menu.labels)
    assert "Resume" in _Menu.labels
    resumed: list = []
    fake._bulk_resume = resumed.extend
    fake._update_queue_action_bar = lambda: None
    App._action_bar_resume(fake)  # type: ignore[arg-type]
    assert resumed == [saved]


def test_failed_job_resume_reaches_bulk_menu_and_action_bar(monkeypatch) -> None:
    import app.app as app_mod

    monkeypatch.setattr(app_mod.tk, "Menu", _Menu)
    failed = _task("error")
    failed.resume_checkpoint_id = "1" * 32
    unrecoverable = _task("error")
    fake = _fake_app([failed, unrecoverable])
    fake._task_has_checkpoint = lambda t: App._task_has_checkpoint(fake, t)
    fake._resumable_tasks = lambda ts: App._resumable_tasks(fake, ts)
    App._bulk_task_menu(fake, [failed, unrecoverable], types.SimpleNamespace(x_root=0, y_root=0))
    assert "Resume" in _Menu.labels

    resumed: list = []
    fake._bulk_resume = resumed.extend
    fake._update_queue_action_bar = lambda: None
    App._action_bar_resume(fake)
    assert resumed == [failed]

def test_cancelled_speaker_pass_still_opens_text(tmp_path):
    task = _task("cancelled", tmp_path, tmp_path / "out", json=True)
    fake = _fake_app([task])
    fake._update_queue_action_bar()
    assert fake.queue_result_buttons["view"].shown
    fake._action_bar_view_transcript()
    assert fake.calls[0][-2:] == (False, task.output_paths)
