"""A chapter file left by a different job is not part of this result."""
from types import SimpleNamespace

from app.app import App
from app.dialogs import share_page


def test_share_page_without_chapters_does_not_borrow_another_recordings_titles(tmp_path, monkeypatch):
    from core import transcriber

    base = str(tmp_path / "briefing")
    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    first = tmp_path / "briefing.wav"
    second = tmp_path / "briefing.mp4"
    first.write_bytes(b"private recording")
    second.write_bytes(b"public recording")
    private = {"start": 0, "end": 4, "text": "Private discussion"}
    public = {"start": 0, "end": 4, "text": "Public remarks"}
    sidecar = [{"start": 0, "end": 4, "title": "Confidential negotiations", "segment_start": 0}]
    outputs = transcriber._write_outputs(base, [private], str(first), ["srt"], chapters=sidecar)
    assert any(path.endswith(".chapters.json") for path in outputs)
    result = transcriber._write_outputs(base, [public], str(second), ["json"], chapters=[])
    transcript = next(path for path in result if path.endswith(".json"))
    assert transcript == str(tmp_path / "briefing (1).json")
    page = tmp_path / "share.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(page))

    App._save_shareable_page_for(SimpleNamespace(), str(second), transcript)

    body = page.read_text(encoding="utf-8")
    assert "Public remarks" in body
    assert "Confidential negotiations" not in body

    # Reverse order also matters: a later sidecar must skip an existing JSON.
    later = transcriber._write_outputs(base, [private], str(first), ["srt"], chapters=sidecar)
    assert str(tmp_path / "briefing (2).chapters.json") in later
