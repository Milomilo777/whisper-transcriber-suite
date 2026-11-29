"""A hostile media name must not corrupt the ``[ti:...]`` tag / ``#`` heading.

LRC has no escape syntax: a reader ends the ``ti`` tag at the first
``]``, so a file named ``mix]tape [2024].mp3`` was tagged ``ti:mix``
and the remainder ``tape [2024]]`` landed in the body, where readers
render it as a stray lyric line. Strip the bracket characters from the
title (the md writer's heading does the same for its markup). macOS and
Linux also accept a newline in a file name, which split the tag line /
heading in two the same way; both writers now collapse control
characters like every other title path (the HTML writer's ``_text``).
"""
from core.writers import lrc, md


def test_lrc_title_brackets_dropped():
    out = lrc.write([], "mix]tape [2024].mp3")
    assert out.splitlines() == ["[ti:mixtape 2024]"]


def test_lrc_title_control_characters_collapsed():
    out = lrc.write([], "my\nsong.mp3")
    assert out.splitlines()[0] == "[ti:my song]"


def test_md_heading_control_characters_collapsed():
    out = md.write([], "my\nsong.mp3")
    assert out.splitlines()[0] == "# my song.mp3"
