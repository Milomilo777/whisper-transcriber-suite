"""What a download row and a failed link lookup tell a person (no Tk needed)."""
from __future__ import annotations

import types
from typing import Any
from unittest.mock import MagicMock

import pytest

from app import app as app_module
from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from app.services.format_service import plain_lookup_error


def _row(tmp_path: Any, **values: Any) -> VideoDownloadTask:
    row = VideoDownloadTask("https://example.org/v", str(tmp_path), "mp4", {}, "clip")
    row.status = "finished"
    for name, value in values.items():
        setattr(row, name, value)
    return row


def test_open_prefers_the_subtitled_video(tmp_path) -> None:
    plain, subbed = tmp_path / "clip.mp4", tmp_path / "clip-subbed.mp4"
    plain.write_bytes(b"1")
    subbed.write_bytes(b"2")
    row = _row(tmp_path, saved_path=str(plain), burned_path=str(subbed))
    opened: list[str] = []
    app = types.SimpleNamespace(_selected_downloads=lambda: [row], _open_file=opened.append,
                                _open_folder=lambda *_a, **_k: opened.append("folder"))
    App._download_action_open(app)  # type: ignore[arg-type]
    assert opened == [str(subbed)]
    subbed.unlink()  # moved away: the download itself is still there
    App._download_action_open(app)  # type: ignore[arg-type]
    plain.unlink()
    App._download_action_open(app)  # type: ignore[arg-type]
    assert opened == [str(subbed), str(plain), "folder"]


class _Menu:
    last: "_Menu"

    def __init__(self, *_a: Any, **_k: Any) -> None:
        self.items: dict[str, Any] = {}
        _Menu.last = self

    def add_command(self, *, label: str, command: Any) -> None:
        self.items[label] = command

    def tk_popup(self, *_a: Any) -> None:
        pass


def test_the_right_click_menu_opens_the_same_file_and_offers_transcribe(tmp_path, monkeypatch) -> None:
    subbed, saved = tmp_path / "clip-subbed.mp4", tmp_path / "talk.mp4"
    subbed.write_bytes(b"2")
    saved.write_bytes(b"1")
    monkeypatch.setattr(app_module.tk, "Menu", _Menu)
    monkeypatch.setattr("app.services.download_service._changed_download", lambda *_a: False)
    opened: list[Any] = []

    def menu(row: VideoDownloadTask) -> dict[str, Any]:
        tree = types.SimpleNamespace(identify_row=lambda _y: "i", selection=lambda: ("i",))
        app = types.SimpleNamespace(download_tree=tree, download_row_map={"i": row}, _open_file=opened.append,
                                    _transcribe_saved_download=opened.append)
        App.download_menu_row(app, types.SimpleNamespace(y=0, x_root=0, y_root=0))  # type: ignore[arg-type]
        return _Menu.last.items

    made = _row(tmp_path, saved_path=str(tmp_path / "gone.mp4"), burned_path=str(subbed), make_subbed_video=True)
    items = menu(made)
    items["Open file"]()
    assert opened == [str(subbed)] and "Transcribe" not in items
    plain = _row(tmp_path, saved_path=str(saved))
    menu(plain)["Transcribe"]()
    assert opened[-1] is plain


@pytest.mark.parametrize("raw, shown", [
    ("ERROR: [generic] video: Unable to download webpage: HTTPSConnection(host='x', port=443): Failed to "
     "resolve 'x' ([Errno 11001] getaddrinfo failed)", "check your connection"),
    ("ERROR: Unsupported URL: https://example.org/", "Could not read formats for this URL"),
    ("ERROR: [generic] video: Unable to download webpage: HTTP Error 404: Not Found (caused by <HTTPError 404: "
     "Not Found>)", "Could not read formats for this URL"),
    ("ERROR: [generic] x: HTTP Error 410: Gone", "Could not read formats for this URL"),
    ("ERROR: [generic] loop: Unable to download webpage: HTTP Error 302: Found (redirect loop detected) (caused by "
     "<HTTPError 302: Found>)", "Could not read formats for this URL"),
    ("ERROR: [youtube] x: Private video", "ERROR: [youtube] x: Private video"),
])
def test_a_failed_lookup_is_said_in_words(raw: str, shown: str) -> None:
    assert shown in plain_lookup_error(raw)
    assert "getaddrinfo" not in plain_lookup_error(raw) and "Unsupported" not in plain_lookup_error(raw)
    assert "HTTP Error" not in plain_lookup_error(raw)


@pytest.mark.parametrize("language, fetched, note", [
    ("", None, "no language detected"),
    ("en", ([], True, 0), "no captions available"),
    ("en", ([], False, 1), "no captions available"),
    ("en", ([], False, 0), "no captions available"),
    ("en", (["clip.en.vtt"], False, 0), None),
])
def test_ticked_subtitles_that_never_came_leave_their_reason_on_the_row(
    tmp_path, monkeypatch, language: str, fetched: Any, note: str | None,
) -> None:
    from queue import Queue

    app = types.SimpleNamespace(download_events=Queue())
    service = DownloadService(app)  # type: ignore[arg-type]
    row = _row(tmp_path, status="running", subtitle_note="old")
    monkeypatch.setattr(service, "resolve_subtitle_lang", lambda _t: language)
    monkeypatch.setattr(service, "_reserve_name", lambda *_a: None)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_a: fetched)
    monkeypatch.setattr("app.services.download_service.write_subtitle_extra_formats", lambda *_a, **_k: [])
    service._subtitle_phase(row, None)
    notes = []
    while not app.download_events.empty():
        event = app.download_events.get_nowait()
        if event[0] == "subtitle_note":
            service._dispatch_event(app, *event)  # type: ignore[arg-type]
            notes.append(row.subtitle_note)
    assert notes == ([note] if note else [])


@pytest.mark.parametrize("link", ["file:///C:/Users/x.mp4", "FILE:///C:/x.mp4", "file://server/share/گفتگو.mp4"])
def test_a_link_to_a_local_file_starts_no_lookup(link: str, monkeypatch) -> None:
    from app.services import format_service

    started: list[str] = []
    monkeypatch.setattr("core._threads.safe_thread", lambda _run, name: started.append(name))
    app = MagicMock(app_config={}, _closing=False)
    app.download_url_var.get.return_value = link
    format_service.FormatService(app).lookup_formats()
    assert not started
    assert app.format_lookup_error == format_service.not_a_link_text()
    app.format_status_var.set.assert_called_with(format_service.not_a_link_text())
    assert format_service.looks_like_link("https://example.org/file:x") and format_service.looks_like_link("file.io/x")
