"""An older result for this same URL must not displace a manual selection."""
import json
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import format_service as fs
from tests.app.test_link_handoff import URL, _download_tab_app


def test_edit_only_clears_the_probe_result():
    app = _download_tab_app(URL, pending="")
    app.format_lookup_after = None
    service = fs.FormatService(app)
    payload = {"title": "First video", "duration": 60}
    service._handle_event("formats", URL, payload)
    assert "First video" in app.format_status_var.get()
    app.download_url_var.set("")
    service.schedule_lookup()
    assert app.format_status_var.get() == ""

    app.download_url_var.set(URL)
    service.schedule_lookup()
    service._handle_event("formats", URL, payload)
    app.format_status_var.set("Installing helper")
    app.download_url_var.set("h")
    service.schedule_lookup()
    assert app.format_status_var.get() == "Installing helper"


def test_late_probe_does_not_reset_the_selected_resolution(monkeypatch):
    app = _download_tab_app(URL, pending="")
    app.format_events = Queue()
    app.format_lookup_after = None
    app.entry_file = __file__
    app.bin_path = lambda: ""
    service = fs.FormatService(app)
    probes = []
    monkeypatch.setattr("core._threads.safe_thread", lambda work, **kw: probes.append(work))
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    monkeypatch.setattr(fs.yt_dlp_update, "wait_while_updating", Mock())
    monkeypatch.setattr(fs, "yt_dlp_js_args", lambda path: [])
    payload = {"title": "Talk", "formats": [
        {"format_id": "18", "ext": "mp4", "resolution": "640x360", "vcodec": "avc1"},
    ]}
    reply = SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
    monkeypatch.setattr(fs.yt_dlp_update, "run_killing_tree", Mock(return_value=reply))

    for _ in range(2):
        app.download_url_var.set(URL)
        service.schedule_lookup()
        _, lookup = app.calls.pop()
        lookup()
    probes[1]()
    service.poll()
    selected = app.video_format_combo["values"][1]
    app.video_format_var.set(selected)
    probes[0]()
    service.poll()

    assert app.video_format_var.get() == selected
    assert app.video_format_map[selected]["format_id"] == "18"
