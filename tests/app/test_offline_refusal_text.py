"""A Work offline refusal is translated on screen, English in the log, and known by its type."""
from __future__ import annotations

from queue import Queue
from types import SimpleNamespace
from typing import Any

import pytest

from app import i18n
from app.offline_text import RefusalText, english_error, refusal_text, shown_error
from core import offline


class _Var:
    def __init__(self, value: Any = "") -> None:
        self.value = value

    def get(self) -> Any:
        return self.value

    def set(self, value: Any) -> None:
        self.value = value


@pytest.fixture
def german():
    before = i18n.current_language()
    i18n.set_language("de")
    yield
    i18n.set_language(before)


def _app(url: str) -> Any:
    from app.services.format_service import FormatService

    logs: list[str] = []
    app: Any = SimpleNamespace(
        download_url_var=_Var(url), format_status_var=_Var(), format_lookup_after=None,
        app_config={}, audio_format_combo={}, video_format_combo={}, audio_format_var=_Var(),
        video_format_var=_Var(), format_events=Queue(), log=logs.append, logs=logs,
        after=lambda *_a: None,
    )
    app.format_service = FormatService(app)
    return app


def test_the_sentence_uses_the_menus_own_names(german):
    text = refusal_text()
    assert "Datei > Offline arbeiten" in text
    assert "File" not in text and "Work offline" not in text


@pytest.mark.parametrize("url", ["https://www.youtube.com/watch?v=jNQXAC9IVRw"])
def test_turning_the_switch_off_retries_in_a_translated_interface(german, url):
    from app.app import App

    app = _app(url)
    offline.set_offline(True)
    app.format_service.lookup_formats()
    assert "Offline arbeiten" in app.format_status_var.get()
    again: list[int] = []
    app.format_service = SimpleNamespace(lookup_formats=lambda: again.append(1))
    offline.set_offline(False)
    App._retry_refused_link_lookup(app)
    assert again == [1]


def test_a_refusal_from_the_lookup_thread_retries_too(german):
    """The switch turned on after the lookup started: the refusal arrives as an event."""
    from app.app import App
    from app.services.format_service import _LookupEvent
    from core.integrations import smtv

    app = _app("https://example.org/v")
    offline.set_offline(True)
    with pytest.raises(smtv.SmtvError) as info:
        smtv._http_get("https://example.org/", timeout=1)
    app.format_events.put(_LookupEvent(
        app.format_service._request, "error", "https://example.org/v", shown_error(info.value)))
    app.format_service.poll()
    assert "Offline arbeiten" in app.format_status_var.get()
    assert any(offline.message("Supreme Master TV") in line for line in app.logs)
    again: list[int] = []
    app.format_service = SimpleNamespace(lookup_formats=lambda: again.append(1))
    App._retry_refused_link_lookup(app)
    assert again == [1]


def test_only_a_refusal_changes():
    plain = shown_error(RuntimeError("disk full"))
    assert plain == "disk full" and not isinstance(plain, RefusalText)
    try:
        try:
            raise offline.OfflineModeError(offline.message("x"))
        except offline.OfflineModeError as error:
            raise RuntimeError("wrapped") from error
    except RuntimeError as error:
        text = shown_error(error)
    assert isinstance(text, RefusalText) and english_error(text) == "wrapped"
    # An error that hides the refusal on purpose is not one.
    try:
        try:
            raise offline.OfflineModeError("x")
        except offline.OfflineModeError:
            raise ValueError("other") from None
    except ValueError as error:
        assert shown_error(error) == "other"


def test_a_worker_process_refusal_is_translated_under_its_queue_row(german):
    from app.services.transcription_service import failure_reason

    reason = failure_reason("a.mp3", offline.message("the Gemini cloud engine"))
    assert "Datei > Offline arbeiten" in reason and "Offline mode is on" not in reason


def test_the_download_warning_shows_the_translation_and_logs_english(german, monkeypatch):
    from tkinter import messagebox

    from app.services.download_service import DownloadService

    shown: list[str] = []
    monkeypatch.setattr(messagebox, "showwarning", lambda _t, text, **_k: shown.append(text))
    logs: list[str] = []
    app: Any = SimpleNamespace(
        format_lookup_error=refusal_text(offline.message("looking up this link")), log=logs.append)
    service = DownloadService(app)
    service._warn_format_missing("video")
    assert "Offline arbeiten" in shown[0]
    assert offline.message("looking up this link") in logs[0]


def test_dialogs_name_the_switch(german):
    from app.dialogs.ai_install import _error_text

    assert "Offline arbeiten" in _error_text(offline.OfflineModeError(offline.message("x")))
