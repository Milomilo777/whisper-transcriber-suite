"""A language hint the engine knows is honoured, not only those the web page lists."""
from __future__ import annotations

import pytest

from core.server.httpd import WEB_LANGUAGE_CODES, normalize_language


@pytest.mark.parametrize("sent, code", [
    ("ur", "ur"), ("bg", "bg"), ("sr-Latn", "sr"), ("MS", "ms"), ("iw", "he"), ("nb-NO", "no"),
])
def test_a_whisper_language_outside_the_page_list_is_kept(sent, code):
    assert normalize_language(sent) == code


@pytest.mark.parametrize("sent", ["klingon", "xx", "xx-BR", "  ", None, 5])
def test_anything_else_still_means_auto_detect(sent):
    assert normalize_language(sent) == ""


def test_every_listed_code_is_one_the_engine_knows():
    assert [c for c in WEB_LANGUAGE_CODES if c and normalize_language(c) != c] == []
