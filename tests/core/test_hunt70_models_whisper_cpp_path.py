"""whisper.cpp ends the process on a model path with an emoji (seen with pywhispercpp 1.5.1)."""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from core.backends import whisper_cpp as wc

SMILE = "me \U0001f600"


@pytest.fixture
def windows(monkeypatch, tmp_path):
    names = {"short": "C:\\Users\\ME1A~1\\ggml.bin"}
    opened: list[str] = []

    class Model:
        """Like pywhispercpp: resolves the path (8.3 names expand again), then opens it."""

        def __init__(self, model, **kwargs):
            self.model_path = str(tmp_path / SMILE / "ggml.bin") if "~1" in model else model
            self._init_model()

        def _init_model(self):
            opened.append(self.model_path)

    def short_name(path, buffer, size):
        buffer.value = names["short"] or path
        return len(buffer.value)

    monkeypatch.setitem(sys.modules, "pywhispercpp", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "pywhispercpp.model", SimpleNamespace(Model=Model))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(
        GetShortPathNameW=short_name)), raising=False)
    monkeypatch.setattr(wc, "is_available", lambda: True)
    monkeypatch.setattr(wc, "default_model_present", lambda path=None: True)
    return tmp_path, names, opened


def test_an_emoji_folder_is_opened_by_its_short_name(windows):
    folder, names, opened = windows
    assert wc.WhisperCppBackend(folder / SMILE / "ggml.bin").load()
    assert opened == [names["short"]]


def test_persian_folders_are_opened_as_they_are(windows):
    folder, _names, opened = windows
    path = folder / "کاربر" / "ggml.bin"
    assert wc.WhisperCppBackend(path).load()
    assert opened == [str(path)]


def test_without_a_short_name_the_load_fails_and_nothing_is_opened(windows):
    folder, names, opened = windows
    names["short"] = ""
    backend = wc.WhisperCppBackend(folder / SMILE / "ggml.bin")
    assert not backend.load()
    assert "cannot use this folder" in (backend.get_error() or "")
    assert not opened
