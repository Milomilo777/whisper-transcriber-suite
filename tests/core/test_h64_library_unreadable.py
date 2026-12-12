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

    def stat(path, *args, **kwargs):
        if path == str(document) and not failures:
            failures.append(path)
            raise OSError(errno.EIO, "share temporarily unavailable")
        return os.stat(path, *args, **kwargs)

    proxy = SimpleNamespace(**{**vars(os), "stat": stat})
    monkeypatch.setattr(exports, "os", proxy)
    report = exports.update_exports(str(transcript), after, scan)
    assert failures == [str(document)]
    assert b"Grace" in document.read_bytes() or any(
        kind == "warning" and document.name in text
        for text, kind in exports.report_notices(report, str(transcript))
    )
