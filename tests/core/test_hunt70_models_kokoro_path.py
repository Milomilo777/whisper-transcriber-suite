"""espeak-ng ends the process when Kokoro's folder has non-English letters (ANSI code page)."""
from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

from core import tts_kokoro


def _windows(monkeypatch, tmp_path, *, code_page=1252, short="C:\\Users\\D8A7~1\\kokoro", folder=None):
    folder = folder or tmp_path / "کاربر علی" / "kokoro"
    seen = {}

    def short_name(path, buffer, size):
        assert path.endswith(folder.name)
        buffer.value = short or path
        return len(buffer.value)

    config = lambda **kwargs: seen.update(kwargs)  # noqa: E731
    sherpa = SimpleNamespace(__version__="1.13.8", OfflineTtsKokoroModelConfig=config,
                             OfflineTtsModelConfig=lambda **kw: None, OfflineTtsConfig=lambda **kw: None,
                             OfflineTts=lambda cfg: object())
    monkeypatch.setitem(sys.modules, "sherpa_onnx", sherpa)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(
        GetACP=lambda: code_page, GetShortPathNameW=short_name)), raising=False)
    monkeypatch.setattr(tts_kokoro, "model_dir", lambda: folder)
    monkeypatch.setattr(tts_kokoro, "_engines", {})
    return folder, seen


def test_the_engine_gets_a_path_espeak_can_open(monkeypatch, tmp_path):
    _folder, seen = _windows(monkeypatch, tmp_path)
    tts_kokoro._load("en-us")
    for key in ("model", "voices", "tokens", "data_dir"):
        assert seen[key].isascii() and seen[key].startswith("C:\\Users\\D8A7~1"), key


def test_no_short_name_is_an_error_not_a_closed_app(monkeypatch, tmp_path):
    _folder, seen = _windows(monkeypatch, tmp_path, short="")
    with pytest.raises(RuntimeError, match="English letters"):
        tts_kokoro._load("en-us")
    assert not seen


def test_a_utf8_code_page_keeps_the_real_path(monkeypatch, tmp_path):
    folder, seen = _windows(monkeypatch, tmp_path, code_page=65001)
    tts_kokoro._load("en-us")
    assert seen["data_dir"] == str(folder / "espeak-ng-data")


def test_a_folder_too_long_for_espeak_files_gets_the_short_name(monkeypatch, tmp_path):
    long = tmp_path / ("a" * 100) / ("b" * 100) / "kokoro"
    _folder, seen = _windows(monkeypatch, tmp_path, folder=long)
    tts_kokoro._load("en-us")
    assert seen["data_dir"].startswith("C:\\Users\\D8A7~1")
