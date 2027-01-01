"""Edits in a transcript opened from a subtitle hit get no crash copy, not even after a Save.

Real code: TranscriptViewer._save_changes and viewer_exports.write_atomically.
Stand-ins: viewer_recovery.Watch (it writes the crash copy), the JSON writer, and a plain
object with the state that TranscriptViewer.__init__ leaves: it starts the watch only `if self._disk_stamp`,
and library.prepare_hit gives no stamp for a subtitle.
"""
import json
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_exports


class Watch:
    started = 0

    def __init__(self, viewer):
        Watch.started += 1

    def close(self):
        pass


@pytest.mark.parametrize("kind", ["ordinary transcript", "subtitle from the library"])
def test_saved_transcript_is_watched_for_a_crash(tmp_path, monkeypatch, kind):
    from core.writers import json_writer
    monkeypatch.setattr(json_writer, "write", lambda rows, **k: json.dumps(rows), raising=False)
    monkeypatch.setattr(tv.viewer_recovery, "Watch", Watch, raising=False)
    monkeypatch.setattr(tv, "notify", lambda *a: None)
    monkeypatch.setattr(viewer_exports, "transcript_locks", lambda *paths: nullcontext())
    monkeypatch.setattr(import_module("core.verified_download"), "replace_with_retry",
                        lambda new, old, **k: new.replace(old), raising=False)

    library = kind != "ordinary transcript"
    path = tmp_path / ("talk.srt.json" if library else "talk.json")
    if not library:
        path.write_text("[]", encoding="utf-8")
    viewer = SimpleNamespace(
        json_path=str(path), media_path="", segments=[{"start": 1.0, "end": 2.0, "text": "hello world"}],
        _dirty=True, _disk_stamp=None if library else viewer_exports.file_stamp(str(path)), _defer_media=library,
        _confirm_legacy_exports=False, _output_paths=(), _mark_unsaved=lambda: None,
        _queue_exports=lambda text: None)
    if not library:
        viewer._recovery = Watch(viewer)  # __init__: if self._disk_stamp: self._recovery = Watch(self)
    Watch.started = 0

    tv.TranscriptViewer._save_changes(viewer)

    assert json.loads(path.read_text(encoding="utf-8"))[0]["text"] == "hello world"  # the Save itself works
    assert Watch.started == 1, "no crash copy: a crash loses every edit made from here on"
