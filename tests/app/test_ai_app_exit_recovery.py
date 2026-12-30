"""App exit must also protect a completed response with no saved file (no Tk)."""
from pathlib import Path

import pytest
import threading
from core import config,llm
from app.dialogs import transcript_viewer as tv
from tests.app.test_ai_worker_startup import viewer
from tests.app.test_viewer_save_workflows import viewer as save_viewer  # noqa: F401 - file fixture
from tests.timing import HANG_TIMEOUT


def test_close_decline_keeps_later_unsaved_provider_result_reachable(tmp_path, monkeypatch):
    from core import _threads
    state = viewer()
    state._dirty = False
    state._vlc_bind_id = state.vlc_seek_after = state._find_dialog = None
    state.vlc_player = state.vlc_instance = None
    destroyed = []
    state.destroy = lambda: destroyed.append(True)
    state.winfo_exists = lambda: not destroyed
    state._post_to_main = lambda callback: None
    blocked = tmp_path / "blocked-profile"
    blocked.write_bytes(b"unrelated original")
    monkeypatch.setattr(config, "user_data_dir", lambda: blocked)
    entered, release = threading.Event(), threading.Event()
    threads = []
    original = _threads.safe_thread
    def spawn(fn, **kwargs):
        thread = original(fn, **kwargs)
        threads.append(thread)
        return thread
    monkeypatch.setattr(_threads, "safe_thread", spawn)
    def work(runner):
        entered.set()
        assert release.wait(HANG_TIMEOUT)
        return "completed while closing, with failed storage"
    asked = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: asked.append(kw) or False)
    tv.TranscriptViewer._run_ai_task(state, "Ask", work, "en")
    assert entered.wait(HANG_TIMEOUT)
    try:
        tv.TranscriptViewer._on_close(state)
        closed_early = state._closing
    finally:
        release.set()
        threads[0].join(timeout=HANG_TIMEOUT)
    assert not threads[0].is_alive()
    assert not closed_early and not destroyed, "The owner of a running response disappeared without consent"
    assert asked == [{"parent": state, "default": "no"}]
    assert state._ai_pending_result.text == "completed while closing, with failed storage"
    assert state._ai_pending_result.save_error
    assert blocked.read_bytes() == b"unrelated original"


def test_app_exit_checks_running_provider_before_irreversible_teardown(monkeypatch):
    state = _memory_viewer()
    state._ai_pending_result = None
    state._ai_worker_state = threading.Event()
    state._ai_worker_state.set()
    App, app = _exit_environment(monkeypatch, state)
    asked = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: asked.append(kw) or False)
    App.on_exit(app)
    assert asked == [{"parent": state, "default": "no"}]
    assert not app._closing and not app._exit_prompt_open


@pytest.mark.parametrize("worker_name", ["_ai_worker_state", "_bilingual_worker_state"])
def test_active_task_discard_is_explicit_and_reused_only_for_that_task(monkeypatch, worker_name):
    state = _memory_viewer()
    state._ai_pending_result = None
    active = threading.Event()
    active.set()
    setattr(state, worker_name, active)
    App, app = _exit_environment(monkeypatch, state)
    asked = []
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *a, **kw: asked.append(kw) or True)
    with pytest.raises(_ExitReached):
        App.on_exit(app)
    assert asked == [{"parent": state, "default": "no"}]


def test_active_task_consent_does_not_cover_a_replacement_task(monkeypatch):
    state = _memory_viewer()
    state._ai_pending_result = None
    original, replacement = threading.Event(), threading.Event()
    original.set()
    replacement.set()
    state._ai_worker_state = original
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"synthetic": state})
    asked = []
    def answer(*args, **kwargs):
        asked.append(state._ai_worker_state)
        if len(asked) == 1:
            original.clear()
            state._ai_worker_state = replacement
            return True
        return False
    monkeypatch.setattr(tv.messagebox, "askyesno", answer)
    assert tv.confirm_unsaved_before_exit() is False
    assert asked == [original, replacement]


def test_active_task_consent_rechecks_a_result_completed_during_its_question(monkeypatch):
    state = _memory_viewer()
    state._ai_pending_result = None
    state._ai_worker_state = threading.Event()
    state._ai_worker_state.set()
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"synthetic": state})
    asked = []
    def answer(title, message, **kwargs):
        asked.append(message)
        assert kwargs == {"parent": state, "default": "no"}
        if len(asked) == 1:
            state._ai_pending_result = llm.SavedAIResult(
                "finished during active-task question", "Ask", state.json_path, save_error="storage failure")
            state._ai_worker_state.clear()
            return True
        return False
    monkeypatch.setattr(tv.messagebox, "askyesno", answer)
    assert tv.confirm_unsaved_before_exit() is False
    assert len(asked) == 2
    assert "still running" in asked[0] and "completed AI result" in asked[1]


@pytest.mark.parametrize("already_decided_edits", [False, True])
def test_app_exit_cannot_skip_unsaved_ai_result(tmp_path, monkeypatch, already_decided_edits):
    state=viewer()
    state._dirty=False
    state.winfo_exists=lambda:True
    blocked=tmp_path / "blocked-profile"
    blocked.write_bytes(b"unrelated original")
    monkeypatch.setattr(config,"user_data_dir",lambda:blocked)
    state._ai_pending_result=llm.save_ai_result("completed answer",action="Ask",source_json="source.json")
    assert not state._ai_pending_result.saved_path and state._ai_pending_result.save_error
    monkeypatch.setattr(tv,"_OPEN_VIEWERS",{"synthetic":state})
    prompts=[]
    monkeypatch.setattr(tv.messagebox,"askyesno",lambda *args,**kwargs:prompts.append(kwargs) or False)
    skip=(state,) if already_decided_edits else ()
    assert tv.confirm_unsaved_before_exit(skip=skip) is False
    assert prompts==[{"parent":state,"default":"no"}]
    assert not state._closing and state._ai_pending_result.text=="completed answer"
    assert blocked.read_bytes()==b"unrelated original"


def test_app_exit_does_not_prompt_for_verified_ai_copy(tmp_path,monkeypatch):
    state=viewer()
    state._dirty=False
    state.winfo_exists=lambda:True
    monkeypatch.setattr(config,"user_data_dir",lambda:tmp_path)
    state._ai_pending_result=llm.save_ai_result("completed saved answer",action="Ask",source_json="source.json")
    assert llm.ai_result_is_saved(state._ai_pending_result)
    monkeypatch.setattr(tv,"_OPEN_VIEWERS",{"synthetic":state})
    prompts=[]
    monkeypatch.setattr(tv.messagebox,"askyesno",lambda *args,**kwargs:prompts.append(kwargs) or False)
    assert tv.confirm_unsaved_before_exit() is True
    assert prompts==[]


def _memory_viewer(text="completed answer"):
    state=viewer()
    state._dirty=False
    state.json_path="synthetic transcript.json"
    state.winfo_exists=lambda:True
    state._ai_pending_result=llm.SavedAIResult(text,"Ask",state.json_path,save_error="synthetic storage refusal")
    return state


def test_result_completed_in_earlier_viewer_during_later_prompt_is_rechecked(monkeypatch):
    first=_memory_viewer()
    first._ai_pending_result=None
    second=_memory_viewer("second answer")
    monkeypatch.setattr(tv,"_OPEN_VIEWERS",{"first":first,"second":second})
    asked=[]
    def answer(*args,**kwargs):
        asked.append(kwargs["parent"])
        if kwargs["parent"] is second:
            first._ai_pending_result=llm.SavedAIResult("new first answer","Ask",first.json_path,save_error="late refusal")
            return True
        return False
    monkeypatch.setattr(tv.messagebox,"askyesno",answer)
    assert tv.confirm_unsaved_before_exit() is False
    assert asked==[second,first]


def test_result_completed_during_transcript_save_prompt_is_rechecked(monkeypatch):
    state=_memory_viewer()
    state._ai_pending_result=None
    state._dirty=True
    def save_edits(show_folder=False):
        state._dirty=False
        state._ai_pending_result=llm.SavedAIResult("finished during edit prompt","Ask",state.json_path,save_error="late refusal")
        return True
    state._confirm_exit=save_edits
    monkeypatch.setattr(tv,"_OPEN_VIEWERS",{"synthetic":state})
    asked=[]
    monkeypatch.setattr(tv.messagebox,"askyesno",lambda *args,**kwargs:asked.append(kwargs["parent"]) or False)
    assert tv.confirm_unsaved_before_exit() is False
    assert asked==[state]


class _ExitReached(Exception):
    pass


class _ExitApp:
    def __init__(self):
        self._closing=False
        self._exit_prompt_open=False
        self._exit_from_tray=True
        self.app_config={}
        self.tray=None
        self.queue=[]
        self.download_queue=[]
    def __setattr__(self,name,value):
        if name=="_closing" and value is True:
            raise _ExitReached("stopped before any real teardown")
        object.__setattr__(self,name,value)


def _exit_environment(monkeypatch,state,live=lambda app:True):
    from app import app as app_module
    from app.app import App
    monkeypatch.setattr(tv,"_OPEN_VIEWERS",{"synthetic":state})
    monkeypatch.setattr(App,"active_server_jobs",lambda app:False)
    monkeypatch.setattr(app_module,"live_save_before_exit",live)
    monkeypatch.setattr(app_module,"_dirty_viewers_now",lambda:[])
    monkeypatch.setattr(app_module,"_finish_viewer_exports",lambda app:None)
    return App,_ExitApp()


def test_late_viewer_veto_preserves_idle_dictation(monkeypatch):
    from app import app as desktop
    from app.services.dictation import Microphone, Session
    from app.widgets.live_tab import save_before_exit
    from types import SimpleNamespace

    state = _memory_viewer()
    state._ai_pending_result = None
    state._dirty = False
    state._confirm_exit = lambda show_folder: False
    App, app = _exit_environment(monkeypatch, state, save_before_exit)
    app.live_lines = []
    session = Session(120, Microphone(None, None), lambda: None, {})
    app.dictation = SimpleNamespace(session=session, unsent={})
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    monkeypatch.setattr(desktop, "_finish_viewer_exports", lambda app: setattr(state, "_dirty", True))
    App.on_exit(app)
    assert state._dirty and not app._closing
    assert not session.stop.is_set()
    assert not session.exit_pending


def test_actual_app_exit_asks_once_for_unchanged_response_across_both_passes(monkeypatch):
    state=_memory_viewer()
    App,app=_exit_environment(monkeypatch,state)
    asked=[]
    monkeypatch.setattr(tv.messagebox,"askyesno",lambda *args,**kwargs:asked.append(kwargs["parent"]) or True)
    with pytest.raises(_ExitReached):
        App.on_exit(app)
    assert asked==[state]


@pytest.mark.parametrize("when", ["clean", "live", "export", "unchanged"])
def test_exit_discard_applies_only_to_the_confirmed_transcript_revision(monkeypatch, when):
    from app import app as desktop

    state = _memory_viewer()
    state._ai_pending_result = None
    state._dirty = when != "clean"
    first = state.segments
    applied = [{"start": 0., "end": 1., "text": "می‌روم 中文"}]
    asked = []

    def ask(show_folder):
        asked.append(state.segments)
        return state.segments is first  # discard the old text, cancel for the new one

    def apply_edit(app):
        state.segments = applied
        state._dirty = True
        return True

    state._confirm_exit = ask
    App, app = _exit_environment(monkeypatch, state)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    if when in ("clean", "live"):
        monkeypatch.setattr(desktop, "live_save_before_exit", apply_edit)
    elif when == "export":
        monkeypatch.setattr(desktop, "_finish_viewer_exports", apply_edit)
    if when == "unchanged":
        with pytest.raises(_ExitReached):
            App.on_exit(app)
        assert asked == [first]
    else:
        App.on_exit(app)
        assert asked == ([applied] if when == "clean" else [first, applied])
        assert not app._closing and not app._exit_prompt_open
        assert state._dirty and state.segments is applied


def test_final_viewer_question_cannot_discard_an_edit_in_another_window(monkeypatch):
    from app import app as desktop

    first, second = _memory_viewer(), _memory_viewer()
    first._ai_pending_result = second._ai_pending_result = None
    first._dirty = True
    App, app = _exit_environment(monkeypatch, first)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"first": first, "second": second})
    monkeypatch.setattr(desktop, "_finish_viewer_exports", lambda app: setattr(second, "_dirty", True))
    initial = first.segments
    asked = []

    def ask_first(show_folder):
        asked.append(first)
        return first.segments is initial

    def ask_second(show_folder):
        asked.append(second)
        first.segments = [{"start": 0., "end": 1., "text": "مراجعة"}]
        return True

    first._confirm_exit, second._confirm_exit = ask_first, ask_second
    App.on_exit(app)
    assert asked == [first, second, first]
    assert not app._closing and not app._exit_prompt_open


@pytest.mark.parametrize("action", ["close", "exit"])
@pytest.mark.parametrize("answer", [True, False])
def test_confirmation_cannot_apply_to_text_changed_inside_its_own_prompt(monkeypatch, action, answer):
    state = _memory_viewer()
    state._ai_pending_result = None
    state._dirty = True
    state._bring_forward = lambda: None
    state._find_dialog = state._vlc_bind_id = state.vlc_seek_after = None
    state.vlc_player = state.vlc_instance = None
    state._close_sound = lambda: None
    actions = []
    state.destroy = lambda: actions.append("destroy")
    state._save_changes = lambda: actions.append("save")
    state._confirm_exit = tv.TranscriptViewer._confirm_exit.__get__(state)
    changed = [{"start": 0., "end": 1., "text": "ภาษาไทย"}]
    prompts = []

    def edit(*args, **kwargs):
        prompts.append(kwargs["parent"])
        state.segments = changed
        return answer

    monkeypatch.setattr(tv.messagebox, "askyesnocancel", edit)
    if action == "close":
        tv.TranscriptViewer._on_close(state)
    else:
        monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"edited": state})
        assert not tv.confirm_unsaved_before_exit()
    assert prompts == [state] and not actions and state._dirty and not state._closing
    assert state.segments is changed


@pytest.mark.parametrize("prompt", ["siblings", "overwrite", "both"])
@pytest.mark.parametrize("replacement", [None, "می‌نویسم", "مراجعة", "修改", "แก้ไข", "Sửa lại"])
def test_save_question_covers_only_the_revision_that_opened_it(save_viewer, monkeypatch, prompt, replacement):
    state = save_viewer
    path = Path(state.json_path)
    state._confirm_legacy_exports = prompt != "overwrite"
    state._output_paths = None
    if prompt != "siblings":
        path.write_bytes(b'[{"start": 0, "end": 1, "text": "External edit"}]')
    original = path.read_bytes()
    subtitle = path.with_suffix(".srt").read_bytes()
    state._apply_cue_text(0, "می‌خوانم", "Edit cue")
    asked = []

    def approve(title, *args, **kwargs):
        asked.append(title)
        if replacement and len(asked) == (2 if prompt == "both" else 1):
            state._apply_cue_text(0, replacement, "Edit cue")
        return True

    monkeypatch.setattr(tv.messagebox, "askyesno", approve)
    state._save_changes()
    assert state._export_idle.wait(HANG_TIMEOUT)
    assert len(asked) == (2 if prompt == "both" else 1)
    if replacement:
        assert state._dirty and state.segments[0]["text"] == replacement
        assert state._output_paths is None
        assert path.read_bytes() == original
        assert path.with_suffix(".srt").read_bytes() == subtitle
    else:
        assert not state._dirty and "می‌خوانم" in path.read_text(encoding="utf-8")
        if prompt != "overwrite":
            assert "می‌خوانم" in path.with_suffix(".srt").read_text(encoding="utf-8")


def test_live_save_exception_keeps_the_app_open(monkeypatch):
    state = _memory_viewer()
    state._ai_pending_result = None

    def refuse(app):
        raise OSError("Cannot save the live recording")

    App, app = _exit_environment(monkeypatch, state, live=refuse)
    App.on_exit(app)
    assert not app._closing and not app._exit_prompt_open and not app._exit_from_tray


@pytest.mark.parametrize("choice", ["discard", "save", "edit-again", "warning"])
def test_exit_waits_for_exports_started_in_the_last_question(save_viewer, monkeypatch, choice):
    from app import app as desktop

    state = save_viewer
    state._dirty = False
    state.winfo_exists = lambda: True
    state._bring_forward = lambda: None
    other = _memory_viewer()
    other._ai_pending_result = None
    other._dirty = True
    questions = []
    waits = []

    def discard_other(show_folder):
        questions.append(other)
        return True

    def answer(*args, **kwargs):
        questions.append(state)
        if len(waits) > 1:
            return None
        return choice != "discard"

    def wait(app):
        waits.append(state.segments)
        if len(waits) == 1:
            state._apply_cue_text(0, "می‌روم", "Edit cue")
            if choice == "warning":
                # The wait ended, but its timeout warning still runs Tk.
                state._save_changes()
        elif len(waits) == 2 and choice == "edit-again":
            state._apply_cue_text(0, "می‌مانم", "Edit cue")

    other._confirm_exit = discard_other
    App, app = _exit_environment(monkeypatch, state)
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"other": other, "late": state})
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", answer)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    monkeypatch.setattr(desktop, "_finish_viewer_exports", wait)
    if choice == "edit-again":
        App.on_exit(app)
        assert not app._closing and not app._exit_prompt_open
        assert state._dirty and state.segments[0]["text"] == "می‌مانم"
        assert questions == [other, state, state]
    else:
        with pytest.raises(_ExitReached):
            App.on_exit(app)
        assert questions == ([other] if choice == "warning" else [other, state])
    assert len(waits) == (1 if choice == "discard" else 2)
    if choice != "discard":
        assert state._export_idle.wait(HANG_TIMEOUT)
        assert "می‌روم" in Path(state.json_path).with_suffix(".srt").read_text(encoding="utf-8")


@pytest.mark.parametrize("clip", [False, True])
def test_exit_waits_for_a_clip_started_during_discard_but_not_a_probe(save_viewer, monkeypatch, tmp_path, clip):
    from types import SimpleNamespace
    from app import app as desktop

    state = save_viewer
    state._dirty = False
    state._file_jobs = 0
    state.master = SimpleNamespace(after=state.after)
    state.winfo_exists = lambda: True
    state._bring_forward = lambda: None
    App, app = _exit_environment(monkeypatch, state)
    path = str(tmp_path / "بخشی‌از گفتگو.mp3") if clip else ""
    name = "viewer-clip" if clip else "viewer-clip-probe"
    waits = []
    started = []

    def answer(*args, **kwargs):
        state._run_file_job(lambda: None, name, lambda: None, path)
        return False  # Discard transcript changes only.

    def wait(app):
        waits.append(tv.unfinished_files())
        if len(waits) == 1:
            state._apply_cue_text(0, "بخشی از گفتگو", "Edit cue")

    monkeypatch.setattr(tv, "_FILE_JOBS", [])
    monkeypatch.setattr(tv, "_start_export_thread", lambda run, name: started.append(name))
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", answer)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    monkeypatch.setattr(desktop, "_finish_viewer_exports", wait)
    with pytest.raises(_ExitReached):
        App.on_exit(app)
    assert started == [name] and state._dirty
    assert waits == ([[], [path]] if clip else [[]])


def test_undo_after_a_later_save_needs_its_own_exit_decision(save_viewer, monkeypatch):
    from app import app as desktop

    state = save_viewer
    state._dirty = False
    state.winfo_exists = lambda: True
    state._bring_forward = lambda: None
    state._apply_cue_text(0, "السابق", "Edit cue")
    App, app = _exit_environment(monkeypatch, state)
    choices = iter([False, True, None])
    asked = []
    waits = []

    def answer(*args, **kwargs):
        asked.append(state.segments[0]["text"])
        return next(choices)

    def wait(app):
        waits.append(state.segments)
        if len(waits) == 1:
            state._apply_cue_text(0, "التالي", "Edit cue")
        elif len(waits) == 2:
            state._undo_edit()

    monkeypatch.setattr(tv.messagebox, "askyesnocancel", answer)
    monkeypatch.setattr(desktop, "_dirty_viewers_now", tv.dirty_viewers)
    monkeypatch.setattr(desktop, "_finish_viewer_exports", wait)
    App.on_exit(app)
    assert asked == ["السابق", "التالي", "السابق"]
    assert not app._closing and state._dirty and state.segments is waits[0]
    assert "التالي" in Path(state.json_path).read_text(encoding="utf-8")


def test_cancelled_exit_does_not_approve_discard_for_a_later_attempt(monkeypatch):
    state=_memory_viewer()
    App,app=_exit_environment(monkeypatch,state,live=lambda app:False)
    answers=iter([True,False])
    asked=[]
    def answer(*args,**kwargs):
        asked.append(kwargs["parent"])
        return next(answers)
    monkeypatch.setattr(tv.messagebox,"askyesno",answer)
    App.on_exit(app)
    assert not app._closing and not app._exit_prompt_open
    App.on_exit(app)
    assert asked==[state,state]
    assert not app._closing and not app._exit_prompt_open


@pytest.mark.parametrize("replacement_body", ["same answer", "new answer"])
def test_approval_does_not_cover_response_replaced_during_question(monkeypatch, replacement_body):
    state = _memory_viewer("same answer")
    original = state._ai_pending_result
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"synthetic": state})
    asked = []

    def answer(*args, **kwargs):
        asked.append(state._ai_pending_result)
        if len(asked) == 1:
            state._ai_pending_result = llm.SavedAIResult(
                replacement_body, "Ask", state.json_path, save_error="new storage refusal"
            )
            return True
        return False

    monkeypatch.setattr(tv.messagebox, "askyesno", answer)
    assert tv.confirm_unsaved_before_exit() is False
    assert len(asked) == 2 and asked[0] is original
    assert asked[1] is state._ai_pending_result and asked[1] is not original
    assert asked[1].text == replacement_body


@pytest.mark.parametrize("arriving_kind", ["ai", "bilingual"])
def test_other_result_kind_completed_during_question_is_rechecked(monkeypatch, arriving_kind):
    from types import SimpleNamespace
    from core.writers import bilingual_srt

    state = _memory_viewer()
    state._pending_bilingual_save = None
    translation = SimpleNamespace(saved_path=None, body="completed translation")
    if arriving_kind == "ai":
        state._ai_pending_result = None
        state._pending_bilingual_save = translation
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {"synthetic": state})
    monkeypatch.setattr(bilingual_srt, "_valid_recovery", lambda result: False)
    asked = []

    def answer(title, message, **kwargs):
        asked.append(message)
        if len(asked) == 1:
            if arriving_kind == "ai":
                state._ai_pending_result = llm.SavedAIResult(
                    "new answer", "Ask", state.json_path, save_error="late storage refusal"
                )
            else:
                state._pending_bilingual_save = translation
            return True
        return False

    monkeypatch.setattr(tv.messagebox, "askyesno", answer)
    assert tv.confirm_unsaved_before_exit() is False
    assert len(asked) == 2
    assert ("AI result" in asked[1]) == (arriving_kind == "ai")
    assert state._pending_bilingual_save is translation
