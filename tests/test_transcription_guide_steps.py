"""Windowless checks for the order of steps in the transcription guides."""

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App
from app.widgets import tabs
from core import sample_clip
from core.task import TranscriptionTask

ROOT = Path(__file__).resolve().parents[1]


def test_batch_guides_set_the_range_before_adding_files(
    tmp_path, monkeypatch, run_batch_checks_inline,
):
    paths = [tmp_path / name for name in ("lecture.wav", "interview.wav")]
    for path in paths:
        path.touch()
    monkeypatch.setattr("app.app.filedialog.askopenfilenames", lambda **kwargs: list(map(str, paths)))
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.dialogs.media_audio.choose_queued_audio", lambda app, task: True)
    host = run_batch_checks_inline(SimpleNamespace(
        queue=[], pb={}, nb=Mock(), t2=object(), log=Mock(), refresh=Mock(),
        _confirm_english_only_model=lambda: True, _ensure_transcribe_ready=lambda: True,
        _selected_transcribe_language=lambda: "", transcribe_start_time_var=Mock(),
        transcribe_end_time_var=Mock(),
    ))
    for method in (App._bulk_enqueue, App._apply_task_options, App._same_job_active):
        setattr(host, method.__name__, method.__get__(host))
    host.transcribe_start_time_var.get.return_value = "0:00:00"
    host.transcribe_end_time_var.get.return_value = "0:00:00"
    # Follow the guide. A routine input check can finish before the next user action.
    text = (ROOT / "docs/tutorial/INSTALL_AND_USE.md").read_text(encoding="utf-8")
    text = text.split("## 2. Transcribe a file", 1)[1].split("\n## ", 1)[0]
    steps = " ".join(re.sub("<[^>]*>", "", text).replace("**", "").lower().split())
    steps = steps.replace("browse files...", "browse").replace("browse files…", "browse")
    select_many = re.search(r"\b(?:pick|choose|select|drop|add|browse)\b[^.]{0,80}\bfiles\b", steps)
    assert select_many, "Include instructions for adding several files"
    range_first = "time range" in steps[:select_many.start()]
    if not range_first:
        App.browse(host)
    host.transcribe_start_time_var.get.return_value = "0:01:00"
    host.transcribe_end_time_var.get.return_value = "0:02:00"
    if range_first:
        App.browse(host)
    assert [(task.clip_start, task.clip_end) for task in host.queue] == [(60, 120)] * 2


def test_offline_walkthrough_explains_how_to_repeat_the_sample():
    guide = (ROOT / "docs/WORK_OFFLINE.md").read_text(encoding="utf-8")
    steps = guide.split("## Test it yourself", 1)[1].split("\n## ", 1)[0]
    actions = tabs.button_states_for_status("finished")
    assert actions["rerun"] and actions["remove"]
    assert "Transcription Queue" in steps and "Re-run" in steps


def test_sample_button_returns_only_after_the_sample_finishes():
    sample = TranscriptionTask(sample_clip.SAMPLE_CLIP_NAME)
    sample.open_when_done = True
    row = Mock()
    row.winfo_manager.return_value = "pack"
    host = SimpleNamespace(
        queue=[sample], transcribe_has_sample=True, transcribe_sample_row=row,
        transcribe_browse_row=Mock(), transcribe_empty_state=Mock(),
        transcribe_empty_headline_var=Mock(),
    )
    sample.status = "running"
    tabs.sync_transcribe_empty_state(host)
    row.pack_forget.assert_called_once()
    row.winfo_manager.return_value = ""
    sample.status = "finished"
    tabs.sync_transcribe_empty_state(host)
    row.pack.assert_called_once_with(pady=(10, 0), after=host.transcribe_browse_row)
    host.transcribe_empty_state.pack.assert_not_called()

    # An unrelated recording with the same file name is not a sample.
    unrelated = TranscriptionTask(sample.file_path)
    unrelated.status = "finished"
    host.queue.append(unrelated)
    row.winfo_manager.return_value = "pack"
    tabs.sync_transcribe_empty_state(host)
    assert row.pack_forget.call_count == 2
