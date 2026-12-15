"""A direct CDN download should keep its media suffix when shortened."""

import pytest

from core.integrations import smtv
from core.watcher import is_media_file
from tests.core.test_fixpack_bl_smtv import _episode_with_file


@pytest.mark.parametrize("stem, suffix, quality, mode", [
    ("a" * 180, ".mp4", "1080p", "video-1080"),
    ("\u4e00" * 70, ".mp3", "audio", "audio"),
])
def test_long_cdn_names_still_identify_the_media(stem, suffix, quality, mode):
    episode = _episode_with_file("shows/" + stem + suffix, quality)
    name = smtv.filename_for(episode, mode)
    assert name.endswith(suffix)
    assert is_media_file(name)
    assert len(name.encode("utf-8")) <= 255
    assert smtv.transcript_filename(episode).endswith(".txt")
