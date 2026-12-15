"""A successful read can sit between a failed stat and a newer save."""
import errno
import json
import os
from types import SimpleNamespace

from core import search


def test_new_size_cannot_be_assigned_to_old_text_after_failed_stat(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "search.db")
    source = tmp_path / "meeting.json"
    path = str(source)
    source.write_text(json.dumps([{"text": "draft"}]), encoding="utf-8")
    old_size = source.stat().st_size
    calls = []
    read = search._read_segments

    def stat(name, *args, **kwargs):
        if name == path:
            calls.append(name)
            if len(calls) == 2:
                raise OSError(errno.EIO, "temporary attribute error")
        return os.stat(name, *args, **kwargs)

    def read_then_save(name):
        segments = read(name)
        source.write_text(json.dumps([{"text": "approved revision"}]), encoding="utf-8")
        return segments

    with monkeypatch.context() as first_pass:
        first_pass.setattr(search, "os", SimpleNamespace(**{**vars(os), "stat": stat}))
        first_pass.setattr(search, "_read_segments", read_then_save)
        search.index_file(path)

    assert source.stat().st_size != old_size
    assert search.index_file(path) == 1
    assert search.index_file(path) == 0
    assert [hit.text for hit in search.search("approved")] == ["approved revision"]
    assert search.search("draft") == []
