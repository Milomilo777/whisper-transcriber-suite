"""A delayed Search window must not undo a same-stamp redaction."""
import os

from core import search


def test_delayed_reader_cannot_republish_redacted_text(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "search_db_path", lambda: tmp_path / "index.db")
    source = tmp_path / "notes.json"
    source.write_text('[{"text":"Alice"}]', encoding="utf-8")
    stamp = source.stat()
    read = search._read_segments

    def read_then_redact(path):
        snapshot = read(path)
        monkeypatch.setattr(search, "_read_segments", read)
        source.write_text('[{"text":"Guest"}]', encoding="utf-8")
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert os.path.samestat(stamp, source.stat())
        assert search.index_file(path) == 1
        return snapshot

    monkeypatch.setattr(search, "_read_segments", read_then_redact)
    search.index_file(str(source))
    assert not search.search("Alice")
    assert [hit.text for hit in search.search("Guest")] == ["Guest"]
    assert search.index_file(str(source)) == 0
