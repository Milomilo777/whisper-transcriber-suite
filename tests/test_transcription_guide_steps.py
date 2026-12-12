"""Windowless checks for the order of steps in the transcription guides."""

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App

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
