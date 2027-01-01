"""Subtitles made from pictures can be read by the current account only (Linux and macOS)."""
import os

import pytest

from core import picture_subtitles


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such file mode")
def test_saved_subtitle_has_the_usual_permissions(tmp_path):
    usual, saved = tmp_path / "usual.txt", tmp_path / "film.srt"
    before = os.umask(0o022)
    try:
        usual.write_bytes(b"x")
        picture_subtitles.stage(saved, b"1\n")
    finally:
        os.umask(before)
    assert oct(saved.stat().st_mode & 0o777) == oct(usual.stat().st_mode & 0o777)  # now: 0o600, not 0o644
