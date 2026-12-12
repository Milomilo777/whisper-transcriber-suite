"""Clearing the handed-off URL cancels the delayed Transcribe action."""

from app import app as main
from app.services.format_service import FormatService
from tests.app.test_link_handoff import URL, _PAYLOAD, _download_tab_app, _transcribe_tab_app


def test_old_transcribe_click_cannot_start_a_later_manual_lookup(monkeypatch):
    monkeypatch.setattr(main, "save_config", lambda cfg: None)
    app = _transcribe_tab_app()
    main.App.add(app)
    assert app.pending_link_start == URL
    form = _download_tab_app(URL, pending=app.pending_link_start)
    form.format_lookup_after = None
    service = FormatService(form)
    monkeypatch.setattr(service, "_store_lookup_blocked", lambda: False)
    form.download_url_var.set("")
    service.schedule_lookup()
    service.lookup_formats()
    service._handle_event("formats", URL, _PAYLOAD)
    assert not any(delay == 0 for delay, _ in form.calls)
    assert not form.pending_link_start

    # A later paste on Download Videos is only a request to see the formats.
    form.download_url_var.set(URL)
    service.schedule_lookup()
    service._handle_event("formats", URL, _PAYLOAD)
    assert form.audio_format_map
    assert not any(delay == 0 for delay, _ in form.calls)


def test_clear_also_cancels_a_start_already_posted_to_tk(monkeypatch):
    form = _download_tab_app(URL, pending=URL)
    form.format_lookup_after = None
    started = []
    form.add_download = lambda: started.append(True)
    service = FormatService(form)
    monkeypatch.setattr(service, "_store_lookup_blocked", lambda: False)
    service._handle_event("formats", URL, _PAYLOAD)
    (delay, start), = form.calls
    assert delay == 0
    form.download_url_var.set("")
    service.schedule_lookup()
    form.download_url_var.set(URL)
    service.schedule_lookup()
    start()
    assert not started
