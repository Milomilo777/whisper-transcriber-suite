"""A short cover refresh must leave the offline copy usable."""

import os
import time

from core.integrations import smtv_books as books
from tests.core.test_smtv_books import _jpeg, _Resp


def test_short_jpeg_refresh_retains_stale_cover(tmp_path, monkeypatch):
    monkeypatch.setattr(books, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(books.offline, "is_offline", lambda: False)
    book = books.BOOKS[0]
    path = tmp_path / f"{book.key}.jpg"
    original = _jpeg()
    path.write_bytes(original)
    then = time.time() - 31 * 86400
    os.utime(path, (then, then))
    response = _Resp(original[:10])
    response.headers["Content-Length"] = str(len(original))
    monkeypatch.setattr(books.urllib.request, "urlopen", lambda *a, **kw: response)

    assert books.fetch_cover(book) == original
    assert path.read_bytes() == original
