"""Viewer actions must still refer to the file or line the user chose."""
from types import SimpleNamespace

import pytest

from app.dialogs import transcript_viewer as tv


@pytest.mark.parametrize("target", ["original", "repair", "transcript", "new"])
def test_page_destination(tmp_path, monkeypatch, target):
    paths = dict(original=tmp_path / "می‌رود.wav", repair=tmp_path / "中文.wav",
                 transcript=tmp_path / "درس.json", new=tmp_path / "درس.html")
    for key in ("original", "repair", "transcript"):
        paths[key].write_bytes(b"keep")
    viewer = SimpleNamespace(segments=[{"text": "می‌رود"}], language="fa",
                             media_path=str(paths["repair"]), json_path=str(paths["transcript"]),
                             _comparison_media_path=str(paths["original"]))
    monkeypatch.setattr(tv.share_page, "ask_options", lambda *a, **kw: ("save", False))
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", lambda **kw: str(paths[target]))
    monkeypatch.setattr(tv.messagebox, "showerror", lambda *a, **kw: None)
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **kw: None)
    tv.TranscriptViewer._save_shareable_page(viewer)
    assert paths["new"].exists() == (target == "new")
    for key in ("original", "repair", "transcript"):
        assert paths[key].read_bytes() == b"keep"
