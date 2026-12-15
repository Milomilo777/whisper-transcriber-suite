"""A later visit on Download Videos must not restart an abandoned request."""
from app.services.format_service import FormatService
from tests.app.test_link_handoff import URL, _PAYLOAD, _download_tab_app


def test_pasting_old_link_after_another_lookup_does_not_auto_start(monkeypatch):
    app = _download_tab_app(URL, pending=URL)
    app.format_lookup_after = None
    service = FormatService(app)
    # Hold each network lookup at the event boundary.
    monkeypatch.setattr("core._threads.safe_thread", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.format_service.offline.is_offline", lambda: False)
    other = "https://example.invalid/other.mp3"
    for url in (other, URL):
        app.download_url_var.set(url)
        service.schedule_lookup()
        delay, lookup = app.calls.pop()
        assert delay == 800
        lookup()
        service._handle_event("formats", url, _PAYLOAD)
        assert app.calls == []
