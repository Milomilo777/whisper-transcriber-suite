"""fetch_episode must fetch the URL clean_url() already accepted.

A link copied from a right-to-left page or a chat app often carries an
invisible formatting mark (zero-width space, RLM, ...) at one or both
ends. ``clean_url`` strips those so the link is recognised as an
episode; the HTTP GET must use that same cleaned text, otherwise
urllib raises UnicodeEncodeError while encoding the request line and
no request is ever sent (``GET /en1/v/123456.html\u200b`` is not
ASCII-encodable).
"""
from __future__ import annotations

import re
from unittest.mock import patch

from core.integrations import smtv

_EPISODE_HTML = (
    '<html><head><title>Episode</title></head><body>'
    '<h1 id="article-title">Episode</h1>'
    "<script>videoPlayerData['videoFile'].push(new Array('720p','e720.mp4'));"
    "videoPlayerData['videoFile'].push(new Array('audio','e.mp3'));</script>"
    "</body></html>"
)


def test_fetch_episode_fetches_the_cleaned_url():
    fetched: list[str] = []

    def _fake_get(url: str, *, timeout: float) -> str:
        # urllib cannot even build a request line for a URL with a
        # non-ASCII invisible mark in it; guard the same way so the
        # failure shows up here and not buried in the HTTP layer.
        url.encode("ascii")
        fetched.append(url)
        return _EPISODE_HTML

    clean = "https://episodes.example/en1/v/123456.html"
    with (
        patch.object(smtv, "SMTV_EPISODE_RE", re.compile(r"^https://episodes\.example/([a-z]+)1/v/(\d+)\.html$")),
        patch.object(smtv, "_http_get", _fake_get),
    ):
        episode = smtv.fetch_episode(clean + "\u200b")

    assert episode.vid == "123456"
    assert [f.quality for f in episode.files] == ["720p", "audio"]
    assert fetched == [clean]
    assert episode.page_url == clean
