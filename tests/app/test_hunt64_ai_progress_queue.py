"""Delay Tk until progress has filled the normal main-thread queue."""
from queue import Queue
from types import SimpleNamespace

import pytest

from app.app import App
from app.dialogs import transcript_viewer as tv
from core import _threads, config, llm
from tests.app.test_ai_worker_startup import viewer


def test_ask_completion_survives_a_full_main_queue_without_duplicate_delivery(tmp_path, monkeypatch):
    state = viewer()
    state.master = SimpleNamespace(_main_thread_calls=Queue(maxsize=1))
    state.master._main_thread_calls.put_nowait(lambda: None)
    state.master.post_to_main = App.post_to_main.__get__(state.master)
    state._post_to_main = tv.TranscriptViewer._post_to_main.__get__(state)
    timers = []
    state.after = lambda delay, callback: timers.append(callback)
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    tv.TranscriptViewer._run_ai_task(state, "Ask", lambda runner: "First answer")
    for callback in list(timers):
        callback()
    assert not state._ai_busy and state._ai_copy_text == "First answer"

    timers.clear()
    state.master._main_thread_calls.get_nowait()
    tv.TranscriptViewer._run_ai_task(state, "Ask", lambda runner: "Second answer")
    for callback in list(timers):
        callback()
    state.master._main_thread_calls.get_nowait()()
    assert state.statuses == [True, False, True, False]
    assert state._ai_copy_text == "Second answer"


@pytest.mark.parametrize("already_full", [False, True])
def test_bilingual_completion_survives_a_full_progress_queue(tmp_path, monkeypatch, already_full):
    capacity = 2000
    scheduled = []
    app = SimpleNamespace(
        _closing=False, _main_thread_calls=Queue(maxsize=capacity),
        after=lambda delay, callback: scheduled.append(callback),
    )
    app.post_to_main = App.post_to_main.__get__(app)
    app._drain_main_calls = App._drain_main_calls.__get__(app)
    state = viewer()
    state.master = app
    timers = []
    state.after = lambda delay, callback: timers.append(callback)
    if already_full:
        for _ in range(capacity):
            app._main_thread_calls.put_nowait(lambda: None)
    state._post_to_main = tv.TranscriptViewer._post_to_main.__get__(state)
    state._finish_bilingual_translate = tv.TranscriptViewer._finish_bilingual_translate.__get__(state)
    state.json_path, state.media_path = str(tmp_path / "talk.json"), ""
    state.segments = [{"start": i, "end": i + 1, "text": "Speech"} for i in range(capacity)]
    state._ai_target_lang_var = SimpleNamespace(get=lambda: "English")
    state._ai_cancel_btn = SimpleNamespace(pack=lambda **kw: None, pack_forget=lambda: None)
    state._ai_progress_var = SimpleNamespace(set=lambda text: None)
    calls, warnings = [], []

    def limited(text, **kwargs):
        calls.append(text)
        if len(calls) == 1:
            return "First response"
        raise llm.RemoteLLMRateLimitError("Daily quota reached")

    state._get_llm_runner = lambda: (SimpleNamespace(translate=limited), "")
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    monkeypatch.setattr(tv.messagebox, "askyesno", lambda *args, **kw: True)
    monkeypatch.setattr(tv.messagebox, "showwarning", lambda *args, **kw: warnings.append(args))
    tv.TranscriptViewer._run_bilingual_translate(state)
    assert len(calls) == 2 and not state._bilingual_worker_state.is_set()
    assert "First response" in (tmp_path / "talk.bilingual.english.srt").read_text(encoding="utf-8")
    if not already_full:
        assert app._main_thread_calls.qsize() <= 2
    for _ in range(capacity // 64 + 2):
        app._drain_main_calls()
    assert app._main_thread_calls.empty()
    if not already_full:
        assert not state._ai_busy and len(warnings) == 1
    for callback in list(timers):
        callback()
    assert not state._ai_busy and len(warnings) == 1
