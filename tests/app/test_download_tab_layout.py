"""Download tab fixes from the second verification pass of the deep review (2026-10-21):
the time boxes after a download is queued, and the action bar above the table (needs Tk).
"""
from __future__ import annotations

import tkinter as tk
from unittest.mock import patch

import pytest

from app.app import App
from core.config import DEFAULT_CONFIG


def test_the_time_boxes_go_back_to_the_whole_video(tmp_path, monkeypatch):
    from app.services import download_service as ds
    from tests.core.test_download_timecode_submission import _enqueue_app

    monkeypatch.setattr(ds, "save_config", lambda _config: None)
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    app, _warnings = _enqueue_app("0:00:30", "0:01:00")
    app.download_folder_var.set(str(tmp_path))
    service = ds.DownloadService(app)
    service.process_queue = lambda: None
    service.enqueue_from_form(interactive=False)
    assert app.download_queue[0].section_start == 30.0
    assert (app.download_start_time_var.get(), app.download_end_time_var.get()) == ("0:00:00", "0:00:00")


def test_the_download_action_bar_sits_above_the_table(tmp_path):
    try:
        root = tk.Tk()
        root.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=dict(DEFAULT_CONFIG)), \
         patch("app.app.save_config"):
        app = App()
    try:
        bar = app.download_action_bar
        table_frame = app.download_tree.master
        order = list(bar.master.pack_slaves())
        assert order.index(bar) < order.index(table_frame)
        assert int(app.download_tree.cget("height")) <= 5
    finally:
        app.destroy()


def test_saved_speed_limit_is_visible_in_download_options(tmp_path):
    try:
        root = tk.Tk()
        root.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    settings = dict(DEFAULT_CONFIG, download_rate_limit_kib=256)
    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=settings), \
         patch("app.app.save_config") as save:
        app = App()
        try:
            app.withdraw()
            app.update_idletasks()
            assert app.download_rate_limit_var.get() == "256"
            assert app.download_more_options.body.winfo_manager()
            app.download_rate_limit_var.set("1024")
            app._save_download_rate_limit()
            assert app.app_config["download_rate_limit_kib"] == 1024
            save.assert_called()
        finally:
            app.destroy()


def test_retyping_link_clears_title_and_closes_caption_gap(tmp_path):
    try:
        root = tk.Tk()
        root.destroy()
    except tk.TclError:
        pytest.skip("No display available for Tkinter tests")
    with patch("core.config.user_config_dir", return_value=tmp_path / "c"), \
         patch("core.config.user_data_dir", return_value=tmp_path / "d"), \
         patch("core.config.user_cache_dir", return_value=tmp_path / "k"), \
         patch("core.stats.post_stats_async", return_value=False), \
         patch("app.app.load_config", return_value=dict(DEFAULT_CONFIG)), \
         patch("app.app.save_config"):
        app = App()
        try:
            app.nb.select(app.t3)
            url = "https://example.invalid/first"
            app.download_url_var.set(url)
            app.format_service._handle_event("formats", url, {
                "title": "Previous video", "subtitles": {"en": [{"ext": "vtt"}]},
            })
            app.update_idletasks()
            assert "Previous video" in app.format_status_var.get()
            assert app.caption_bar_label.winfo_ismapped()
            form = app.caption_bar_label.master.master
            folder = next(w for w in form.grid_slaves(row=1)
                          if "textvariable" in w.keys() and str(w["textvariable"]) == str(app.download_folder_var))
            quality = app.download_more_options  # the row under the folder
            old_y = quality.winfo_rooty()

            # Only flush geometry work. The delayed lookup must not run yet.
            app.download_url_var.set("h")
            app.update_idletasks()
            assert not app.caption_bar_label.winfo_ismapped()
            assert quality.winfo_ismapped()
            assert folder.winfo_ismapped()
            folder_y = folder.winfo_rooty()
            assert folder_y + folder.winfo_height() <= quality.winfo_rooty()
            assert quality.winfo_rooty() < old_y
            assert app.format_status_var.get() == ""
            new_y = quality.winfo_rooty()
            app.download_url_var.set("ht")
            app.update_idletasks()
            assert folder.winfo_rooty() == folder_y
            assert quality.winfo_rooty() == new_y
        finally:
            app.destroy()
