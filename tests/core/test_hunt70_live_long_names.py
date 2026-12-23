"""Shortened names keep letters whole; errors keep relative text after a word."""
from __future__ import annotations

import unicodedata
import urllib.parse

import pytest

from core.server.jobs import _fit_filename, _safe_filename, redact_paths
from core.server.lanfetch import _file_name

_KI = "\u0915\u0940"  # Hindi "ki": a letter and its vowel sign


@pytest.mark.parametrize("limit", [20, 21, 22, 23, 24, 25])
def test_a_byte_limit_never_takes_a_vowel_sign_from_its_letter(limit):
    stem = _fit_filename(_KI * 10, ".mp3", limit)[:-4]
    assert stem and len(stem) % 2 == 0, "a letter was left without its sign"


@pytest.mark.parametrize("lead", ["", "a"])
def test_a_long_upload_name_is_cut_before_a_letter(lead):
    name = _safe_filename(lead + _KI * 200 + ".mp3")
    stem = name[len(lead):-4]
    assert stem and len(stem) % 2 == 0


@pytest.mark.parametrize("lead", ["", "a"])
def test_a_long_link_name_is_cut_before_a_letter(lead):
    url = "http://nas.local/" + urllib.parse.quote(lead + _KI * 100 + ".mp3")
    stem = _file_name(url, "audio/mpeg")[len(lead):-4]
    assert stem and len(stem) % 2 == 0


def test_a_cut_leaves_no_joiner_hanging():
    stem = _fit_filename("\u0645\u06cc\u200c\u0631\u0648", ".x", 4 + 3 + 2)[:-2]
    assert stem == "\u0645\u06cc"


def test_a_name_that_is_only_marks_after_one_letter_is_not_emptied():
    name = _safe_filename("a" + "\u0301" * 300 + ".mp3")
    assert name.endswith(".mp3") and len(name) > 4
    assert unicodedata.category(name[0]).startswith("L")


@pytest.mark.parametrize("text", [
    _KI + "/a/b",
    "\u0e14\u0e35/a/b",
    "caf\u0065\u0301/menu/today",
    "\u0645\u06cc\u200c/a/b",
])
def test_relative_text_after_a_word_with_marks_is_not_read_as_a_path(text):
    assert redact_paths("see " + text) == "see " + text


@pytest.mark.parametrize("text, shown", [
    ("failed: /home/u/a.wav", "failed: a.wav"),
    (_KI + " /home/u/a.wav", _KI + " a.wav"),
    ("\u2764\ufe0f/home/u/a.wav", "\u2764\ufe0fa.wav"),  # no letter: still a path
])
def test_a_real_path_is_still_shortened(text, shown):
    assert redact_paths(text) == shown
