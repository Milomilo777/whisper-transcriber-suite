"""A failed attribute lookup does not imply the export was deleted."""
import errno
import json
import os
from types import SimpleNamespace

from app.dialogs import viewer_exports as exports


def test_save_warns_about_a_listed_export_if_stat_fails(tmp_path, monkeypatch):
    transcript = tmp_path / "meeting.json"
    document = tmp_path / "meeting.txt"
    before = [{"start": 0, "end": 1, "text": "Alice"}]
    transcript.write_text(json.dumps(before), encoding="utf-8")
    document.write_bytes(exports.render_bytes("txt", before, ""))
    scan = exports.scan_exports(str(transcript), before, None)
    assert str(document) in scan.synced
    after = [{**before[0], "text": "Grace"}]
    transcript.write_text(json.dumps(after), encoding="utf-8")

    # Directory enumeration succeeds. The following stamp lookup fails once.
    failures = []

    def fstat(fd):
        if not failures:
            failures.append(fd)
            raise OSError(errno.EIO, "share temporarily unavailable")
        return os.fstat(fd)

    def lstat(path, *args, **kwargs):
        if path == str(document):
            raise OSError(errno.EIO, "share still unavailable")
        return os.lstat(path, *args, **kwargs)

    proxy = SimpleNamespace(**{**vars(os), "fstat": fstat, "lstat": lstat})
    monkeypatch.setattr(exports, "os", proxy)
    report = exports.update_exports(str(transcript), after, scan)
    assert len(failures) == 1
    assert b"Grace" in document.read_bytes() or any(
        kind == "warning" and document.name in text
        for text, kind in exports.report_notices(report, str(transcript))
    )


def test_previously_matched_export_missing_from_listing_is_rechecked(tmp_path, monkeypatch):
    transcript = str(tmp_path / "meeting.json")
    document = tmp_path / "meeting.txt"
    before = [{"start": 0, "end": 1, "text": "Alice"}]
    document.write_bytes(exports.render_bytes("txt", before, ""))
    scan = exports.scan_exports(transcript, before, None)
    monkeypatch.setattr(exports, "sibling_files", lambda path: [])
    report = exports.update_exports(transcript, [{**before[0], "text": "Grace"}], scan)
    assert report.updated == [str(document)]
    assert b"Grace" in document.read_bytes()
