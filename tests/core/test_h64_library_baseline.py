"""Lose the initial stat, then make an unmistakably larger external edit."""
import errno
import json
import os
from types import SimpleNamespace

from app.dialogs import transcript_viewer as viewer
from app.dialogs import viewer_exports


def test_missing_initial_stamp_does_not_authorize_replacing_newer_json(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    before = [{"start": 0, "end": 1, "text": "Yes"}, {"start": 1, "end": 2, "text": "Next"}]
    path.write_text(json.dumps(before), encoding="utf-8")
    window = SimpleNamespace(
        json_path=str(path), media_path=None, _scan_siblings=lambda text: None,
        _queue_exports=lambda text: None, _confirm_legacy_exports=False, _output_paths=None,
    )

    def unavailable(*args, **kwargs):
        raise OSError(errno.EIO, "temporary share failure")

    with monkeypatch.context() as opening:
        opening.setattr(viewer_exports, "os", SimpleNamespace(**{**vars(os), "stat": unavailable}))
        opening.setattr(viewer, "os", SimpleNamespace(**{**vars(os), "fstat": unavailable}))
        viewer.TranscriptViewer._load_segments(window)
    assert window.segments == before
    correction = "Yes, if the board first approves it."
    revised = [{**before[0], "text": correction}, before[1]]
    path.write_text(json.dumps(revised), encoding="utf-8")
    window.segments[1]["text"] = "Next item"
    window._dirty = True
    prompts = []
    monkeypatch.setattr(viewer.messagebox, "askyesno", lambda *a, **kw: prompts.append(a))
    monkeypatch.setattr(viewer, "notify", lambda *a, **kw: None)
    monkeypatch.setattr(viewer, "show_error", lambda *a, **kw: None)

    viewer.TranscriptViewer._save_changes(window)

    assert len(prompts) == 1
    assert window._dirty
    assert json.loads(path.read_text(encoding="utf-8"))[0]["text"] == correction
