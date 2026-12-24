"""The Queue's action buttons sit above the list, as on the Download tab.

Below the table they fell under the visible part of the tab in a small window, and the two
tabs put the same kind of bar in different places (deep review of tabs 1-3, 2026-10-21). The
line that says why the selected job failed is directly below the list. Needs Tk.
"""
from __future__ import annotations

import tkinter as tk
from unittest.mock import patch

import pytest

from core.task import TranscriptionTask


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


def _packed(app) -> list:
    return app.queue_action_bar.master.pack_slaves()


def test_the_buttons_come_before_the_list(app) -> None:
    order = _packed(app)
    assert order.index(app.queue_action_bar) < order.index(app.tree.master)


def test_the_failure_line_sits_directly_below_the_list(app) -> None:
    job = TranscriptionTask("talk.mp3")
    job.status, job.error_reason = "error", "The file could not be read."
    app.queue.append(job)
    app.refresh()
    app.tree.selection_set(app.tree.get_children()[0])
    app._update_queue_action_bar()
    assert app.queue_failure_label.winfo_manager() == "pack"
    assert app.queue_failure_var.get() == "The file could not be read."
    below = app.queue_failure_label.master.master
    # Packed before the list, from the bottom: in a short window the list gives way to it.
    assert str(below.pack_info()["side"]) == "bottom"
    assert _packed(app).index(below) < _packed(app).index(app.tree.master)
    assert below.pack_slaves()[0] is app.queue_failure_label.master
    app.queue.clear()
    app.refresh()
    app._update_queue_action_bar()
    app.update_idletasks()
    assert app.queue_failure_label.master.winfo_reqheight() <= 1  # it leaves no gap


def test_only_the_buttons_that_apply_are_shown(app) -> None:
    def shown() -> list[str]:
        return [str(b.cget("text")) for b in app.queue_action_bar.pack_slaves()]

    job = TranscriptionTask("talk.mp3")
    job.status = "running"
    app.queue.append(job)
    app.refresh()
    app.tree.selection_set(app.tree.get_children()[0])
    app._update_queue_action_bar()
    assert shown() == ["Pause", "Cancel"]
    assert app.queue_status_line.winfo_manager() and not app.queue_clear_btn.winfo_manager()
    job.status = "cancelled"
    app.refresh()
    assert shown() == ["Re-run", "Remove"]
    job.resume_checkpoint_id = "1" * 32
    app.refresh()
    app._update_queue_action_bar()
    assert shown() == ["Resume", "Re-run", "Remove"]
    assert not app.queue_status_line.winfo_manager() and app.queue_clear_btn.winfo_manager()
    app.tree.selection_set(())
    app._update_queue_action_bar()
    assert shown() == ["Select a job in the list to use these buttons"]


def test_a_failed_job_is_selected_once_nothing_runs(app) -> None:
    """Its reason and its repair button show only while its row is selected."""
    running, failed = TranscriptionTask("a.mp3"), TranscriptionTask("b.mp3")
    running.status, failed.status = "running", "error"
    app.queue.extend([running, failed])
    app.refresh()
    assert app._selected_tasks() == [running]
    running.status = "finished"
    app.refresh()
    assert app._selected_tasks() == [failed]
    following = TranscriptionTask("c.mp3")
    following.status = "running"
    app.queue.append(following)
    app.refresh()
    assert app._selected_tasks() == [following]  # the app's own pick gives way to the next job
    following.status = "finished"
    app.refresh()
    app.tree.selection_set(app.tree.get_children()[0])  # the person picks another row: it stays
    app.refresh()
    assert app._selected_tasks() == [running]


def test_an_empty_queue_offers_add_files(app, monkeypatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(app, "browse", lambda: asked.append(str(app.nb.select())))
    app.refresh()
    assert app.queue_empty_state.winfo_manager() == "pack" and not app.queue_filled.winfo_manager()
    app.nb.select(app.t2)
    app.add_files_from_queue()
    assert asked == [str(app.t1)]
    app.queue.append(TranscriptionTask("a.mp3"))
    app.refresh()
    assert app.queue_filled.winfo_manager() == "pack" and not app.queue_empty_state.winfo_manager()


def test_smaller_model_retry_is_visible_and_requires_confirmation(app, monkeypatch) -> None:
    job = TranscriptionTask("talk.mp3")
    job.status = "error"
    job.error_reason = "Ran out of memory"
    job.failed_backend = "faster_whisper"
    job.failed_model = "large-v3"
    job.failure_clue = {"exception_family": "MemoryError"}
    app.app_config["transcribe_backend"] = "faster_whisper"
    app.queue.append(job)
    app.refresh()
    app.tree.selection_set(app.tree.get_children()[0])
    app._update_queue_action_bar()
    assert app.queue_smaller_model_button.winfo_manager() and app.queue_repair_row.winfo_manager()

    def switch(slug: str) -> bool:
        app.app_config["whisper_model"] = slug
        return True

    monkeypatch.setattr(app, "_switch_transcribe_model", switch)
    monkeypatch.setattr(app, "_ensure_transcribe_ready", lambda: True)
    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *args, **kwargs: False)
    app.queue_smaller_model_button.invoke()
    assert app.queue == [job]

    monkeypatch.setattr("app.app.messagebox.askyesno", lambda *args, **kwargs: True)
    app.queue_smaller_model_button.invoke()
    # The new job stands in place of the failed row: the same file was in the list twice.
    assert len(app.queue) == 1
    retry = app.queue[0]
    assert retry is not job
    assert retry.retry_model == ("faster_whisper", "faster-whisper-large-v3-turbo")
    assert retry.retry_output_id and not retry.resume


def test_low_memory_banner_can_be_dismissed(app) -> None:
    assert not app.low_memory_banner.winfo_manager()
    app.show_low_memory_warning("large-v3", "small")
    assert app.low_memory_banner.winfo_manager() == "pack"
    assert "small" in app.low_memory_banner_var.get().lower()
    app._dismiss_low_memory_warning()
    assert not app.low_memory_banner.winfo_manager()
