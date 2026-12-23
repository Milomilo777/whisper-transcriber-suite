"""A file fetched from a LAN link keeps its words; an emoji name keeps its type."""
from __future__ import annotations

import unicodedata
import urllib.parse

import pytest

from core.server.jobs import _safe_filename
from core.server.lanfetch import _file_name


def _from_link(name: str) -> str:
    return _file_name("http://nas.local/share/" + urllib.parse.quote(name), "audio/mpeg")


@pytest.mark.parametrize("name", [
    "\u0939\u093f\u0928\u094d\u0926\u0940 \u092d\u093e\u0937\u0923.mp3",  # Hindi
    "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e23\u0e31\u0e1a.mp3",  # Thai
    "\u05e9\u05b8\u05c1\u05dc\u05d5\u05b9\u05dd.mp3",  # Hebrew with points
    unicodedata.normalize("NFD", "\u00c9l\u00e9onore caf\u00e9.mp3"),
    "\u0645\u06cc\u200c\u0631\u0648\u0645.mp3",  # Persian with a joiner
])
def test_link_names_keep_vowel_signs_accents_and_joiners(name):
    assert _from_link(name) == name


@pytest.mark.parametrize("sent, saved", [
    ("\U0001f399 show \U0001f389.mp3", "_ show _.mp3"),
    ("I \u2764\ufe0f it.mp3", "I _ it.mp3"),
    ("\U0001f468\u200d\U0001f469\u200d\U0001f467 trip.mp3", "_ trip.mp3"),
    ("a<>:b.mp3", "a_b.mp3"),
])
def test_link_names_replace_the_rest_without_invisible_leftovers(sent, saved):
    assert _from_link(sent) == saved


@pytest.mark.parametrize("name", ["\U0001f389\U0001f38a.mp3", "?!.mp3", "\u2764\ufe0f.mp3"])
def test_an_upload_named_with_symbols_only_keeps_its_extension(name):
    saved = _safe_filename(name)
    assert saved.startswith("upload-") and saved.endswith(".mp3")
    assert _safe_filename(saved) == saved
