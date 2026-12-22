"""A folder typed without its drive is refused everywhere; "~" and variables are expanded."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.dialogs import advanced, hub_setup, quick_start
from app.services import download_service as ds
from core.paths import typed_folder


class _Var:
    def __init__(self, value: Any = "") -> None:
        self.value = value

    def get(self) -> Any:
        return self.value

    def set(self, value: Any) -> None:
        self.value = value


@pytest.fixture
def warnings(monkeypatch, tmp_path):
    from tkinter import messagebox

    monkeypatch.chdir(tmp_path)
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(messagebox, "showwarning", lambda title, text, **_k: seen.append((title, text)))
    return seen


RELATIVE = ["Videos", "-5", "a/b", ".", "..", "%WTS_NOT_SET%/x"]
if os.name == "nt":
    RELATIVE += ["\\Videos", "/Videos", "C:Videos"]


@pytest.mark.parametrize("typed", RELATIVE)
def test_a_relative_folder_is_not_a_folder(typed):
    with pytest.raises(FileNotFoundError) as info:
        typed_folder(typed)
    assert info.value.filename == typed


def test_home_variables_and_quotes(monkeypatch, tmp_path):
    monkeypatch.setenv("WTS_TEST_HOME", str(tmp_path))
    assert typed_folder("~") == os.path.expanduser("~")
    assert Path(typed_folder("~/Videos")) == Path.home() / "Videos"
    assert Path(typed_folder("$WTS_TEST_HOME/Videos")) == tmp_path / "Videos"
    if os.name == "nt":
        assert Path(typed_folder("%WTS_TEST_HOME%\\Videos")) == tmp_path / "Videos"
        assert typed_folder("\\\\server\\share\\x") == "\\\\server\\share\\x"
    assert typed_folder(f'"{tmp_path}"') == str(tmp_path)
    # An absolute folder is never rewritten, not even when its name looks like a variable.
    literal = str(tmp_path / "$WTS_TEST_HOME")
    assert typed_folder(literal) == literal


def _form(folder: str) -> Any:
    return SimpleNamespace(
        download_url_var=_Var("https://example.invalid/v"), download_folder_var=_Var(folder),
        app_config={"download_folder": "before"}, download_mode_var=_Var("Audio"),
        audio_format_var=_Var(""), video_format_var=_Var(""), output_format_var=_Var("mp3"),
        ensure_online=lambda _what: pytest.fail("asked to go online for a folder that is not one"),
    )


@pytest.mark.parametrize("start", ["enqueue_from_form", "enqueue_caption_only_from_form"])
def test_the_download_tab_refuses_it_and_creates_nothing(warnings, monkeypatch, tmp_path, start):
    monkeypatch.setattr(ds, "caption_shortcut_allowed", lambda _app: True)
    app = _form("Videos")
    getattr(ds.DownloadService(app), start)()
    assert [title for title, _text in warnings] == ["Folder unavailable"]
    assert "Videos" in warnings[0][1]
    assert not (tmp_path / "Videos").exists() and app.app_config == {"download_folder": "before"}


def test_the_download_tab_shows_where_home_is():
    app = _form("~/Videos")
    assert ds._chosen_folder(app) == app.download_folder_var.get()
    assert Path(app.download_folder_var.get()) == Path.home() / "Videos"


def test_the_model_folder_window_refuses_it(warnings, tmp_path):
    dialog: Any = SimpleNamespace(_path_var=_Var("models"), _config={})
    dialog._probe_writable = lambda _path: pytest.fail("a relative folder was tried")
    dialog._warn_unwritable = lambda path: hub_setup.HubSetupDialog._warn_unwritable(dialog, path)
    hub_setup.HubSetupDialog._on_ok(dialog)
    assert [title for title, _text in warnings] == ["Folder not writable"]
    assert dialog._config == {} and not (tmp_path / "models").exists()


def test_the_watched_folder_is_refused_before_anything_is_saved(warnings, monkeypatch):
    monkeypatch.setattr(advanced, "save_config", lambda _cfg: pytest.fail("saved"))
    dialog: Any = SimpleNamespace(
        _watched_folder=_Var("inbox"), _watched_folder_enabled=_Var(True),
        app=SimpleNamespace(app_config={"watched_folder": ""}))
    advanced.AdvancedDialog._save_and_close(dialog)
    assert [title for title, _text in warnings] == ["Folder unavailable"]
    assert dialog.app.app_config == {"watched_folder": ""}


def test_a_relative_watched_folder_from_an_old_config_is_not_watched(monkeypatch, tmp_path):
    from app import app as main

    monkeypatch.chdir(tmp_path)
    (tmp_path / "inbox").mkdir()
    monkeypatch.setattr(main, "FolderWatcher", lambda *_a: pytest.fail("watched"))
    logs: list[str] = []
    app: Any = SimpleNamespace(_folder_watcher=None, log=logs.append, app_config={
        "watched_folder_enabled": True, "watched_folder": "inbox"})
    main.App._restart_watched_folder(app)
    assert "not a directory" in logs[0]


def test_quick_start_uses_the_same_rule():
    assert quick_start.typed_folder is typed_folder
