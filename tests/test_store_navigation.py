"""Check both UI variants without starting services, workers or network requests."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from app.widgets import offline_status
from core import distribution


def edition(monkeypatch, store):
    monkeypatch.setattr(distribution, "is_store_build", lambda: store)


@pytest.mark.parametrize("store", [True, False])
def test_main_tabs_build_only_available_tools(monkeypatch, store):
    edition(monkeypatch, store)
    host = Mock()
    monkeypatch.setattr(ui, "voice_clone_tab_enabled", lambda: True)
    monkeypatch.setattr(ui.ui_language, "build_button", Mock())
    for name in ("Frame", "Label", "Button", "Notebook"):
        monkeypatch.setattr(ui.ttk, name, Mock())
    monkeypatch.setattr(ui.tk, "StringVar", Mock())
    monkeypatch.setattr(ui, "px", int)
    monkeypatch.setattr(ui.tokens, "themed", Mock())
    monkeypatch.setattr(ui, "rtl_layout", Mock())
    monkeypatch.setattr("app.widgets.tabs.fit_or_scroll", Mock())
    for name in ("transcribe", "live", "queue", "download", "server", "voice_clone", "smtv"):
        monkeypatch.setattr(ui, f"build_{name}_tab", Mock())
    ui.App._build_tabs(host)
    assert host.nb.add.call_count == (5 if store else 7)
    assert host.nb.add.call_args_list[-1].args == (host.t8,)
    for name in ("transcribe", "live", "queue", "download", "smtv"):
        getattr(ui, f"build_{name}_tab").assert_called_once()
    for name in ("server", "voice_clone"):
        assert getattr(ui, f"build_{name}_tab").called is not store


def test_store_privacy_and_prompts(monkeypatch):
    edition(monkeypatch, True)
    links = [url for label, url in ui.build_about_links()]
    assert "https://whisper-transcriber-suite.com/store/" in links
    assert all("github.com" not in url for url in links)
    network = " ".join(offline_status.network_use_lines({"telemetry_opt_in": False}))
    assert "model download" in network
    assert "Links and video downloads go online" in network
    assert "Link lookups" not in network
    assert "GitHub" not in network
    host = SimpleNamespace(_closing=False, app_config={}, _star_save=Mock())
    ui.App.note_job_success(host)
    host._star_save.assert_not_called()


def test_store_blocks_pasted_url_without_download_widgets(monkeypatch):
    edition(monkeypatch, True)
    host = Mock()
    host.fv.get.return_value = "https://example.invalid/video"
    ui.App.add(host)
    host.download_url_var.set.assert_not_called()
    host.nb.select.assert_not_called()
    host.browse.assert_called_once()


def test_store_resume_with_server_module_absent(monkeypatch):
    import sys
    edition(monkeypatch, True)
    monkeypatch.setitem(sys.modules, "core.server.jobs", None)
    ui.App._maybe_offer_crash_resume(SimpleNamespace(history=None))


def test_store_viewer_can_save_without_server_or_ai(monkeypatch, tmp_path):
    import sys
    from app.dialogs import transcript_viewer, viewer_exports

    edition(monkeypatch, True)
    monkeypatch.setitem(sys.modules, "core.server.jobs", None)
    monkeypatch.setitem(sys.modules, "core.llm", None)
    folder = tmp_path / ("a" * 32) / "متن"
    folder.mkdir(parents=True)
    path = folder / "clip.srt"
    text = "سلام".encode()
    viewer_exports.write_atomically(str(path), text, create_only=True)
    assert path.read_bytes() == text
    with pytest.raises(FileExistsError):
        viewer_exports.write_atomically(str(path), b"bad", create_only=True)
    assert path.read_bytes() == text
    assert transcript_viewer._confirm_ai_discard(SimpleNamespace(), {})


def test_store_menu_respects_statistics_switch(monkeypatch):
    edition(monkeypatch, True)
    host = SimpleNamespace(app_config={}, _report_menu=Mock(), _report_menu_index=7)
    for consent, state in [(False, "disabled"), (True, "normal"), (False, "disabled")]:
        host.app_config["telemetry_opt_in"] = consent
        ui.App._sync_report_menu(host)
        host._report_menu.entryconfigure.assert_called_with(7, state=state)

def test_store_does_not_lock_direct_installer(monkeypatch):
    import ctypes
    import gui
    edition(monkeypatch, True)
    monkeypatch.setattr(gui.sys, "platform", "win32")
    monkeypatch.setattr(gui, "_app_mutex", None)
    loader = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", loader, raising=False)
    gui._hold_app_mutex()
    loader.assert_not_called()
    assert distribution.runtime_overrides()["cpu_warning_shown"] is True


@pytest.mark.parametrize("store", [True, False])
def test_chapter_hint_matches_edition(monkeypatch, store):
    from app.dialogs import transcript_viewer as viewer
    edition(monkeypatch, store)
    label = Mock()
    monkeypatch.setattr(viewer.ttk, "Label", label)
    monkeypatch.setattr(viewer.ttk, "Treeview", Mock())
    monkeypatch.setattr(viewer, "px", lambda n: n)
    monkeypatch.setattr(viewer.tokens, "themed", lambda n: n)
    monkeypatch.setattr(viewer.fonts, "font", Mock())
    viewer.TranscriptViewer._build_chapters_panel(Mock(), Mock())
    assert ("AI Tools" in label.call_args.kwargs["text"]) is (not store)


@pytest.mark.parametrize("store", [True, False])
def test_statistics_only_shows_available_jobs(monkeypatch, store):
    from app.dialogs import statistics
    edition(monkeypatch, store)
    labels = Mock()
    monkeypatch.setattr(statistics.tk, "Toplevel", Mock())
    monkeypatch.setattr(statistics.ttk, "Frame", Mock())
    monkeypatch.setattr(statistics.ttk, "Label", labels)
    monkeypatch.setattr(statistics.ttk, "Button", Mock())
    monkeypatch.setattr(statistics.fonts, "font", Mock())
    monkeypatch.setattr(statistics, "place_over", Mock())
    monkeypatch.setattr(statistics, "px", lambda n: n)
    host = Mock()
    host.history.stats.return_value = dict(downloads_finished=0, downloads_total=0,
                                           transcriptions_finished=0, transcriptions_total=0,
                                           transcription_minutes=0, top_languages=[])
    host.winfo_width.return_value = host.winfo_height.return_value = 800
    host.winfo_rootx.return_value = host.winfo_rooty.return_value = 0
    monkeypatch.setattr(statistics.sys, "platform", "win32")
    statistics.show_statistics(host)
    names = [call.kwargs["text"] for call in labels.call_args_list]
    assert "Transcriptions" in names
    assert ("Downloads" in names) is (not store)
