"""An earlier SRT-only job must not donate its chapters to a new JSON-only job."""
from pathlib import Path

from app.app import App
from app.dialogs import share_page
from core import chapters
from tests.core.test_chapters_sidecar_template import transcriber  # noqa: F401


def test_page_omits_another_recordings_chapters(transcriber, tmp_path, monkeypatch):
    base = str(tmp_path / "talk")
    first = [{"text": "Unrelated planning notes.", "start": 0.0, "end": 2.0}]
    second = [{"text": "Current agenda.", "start": 0.0, "end": 2.0}]
    monkeypatch.setattr(transcriber, "config", {"output_filename_template": "{base}.{ext}"})
    for extension in (".wav", ".mp3"):
        Path(base + extension).touch()
    earlier = transcriber._write_outputs(
        base, first, base + ".wav", ["srt"], chapters=chapters.build_chapters(first),
    )
    titles = Path(next(p for p in earlier if p.endswith(".chapters.json")))
    assert "Unrelated planning notes" in titles.read_text(encoding="utf-8")
    later = transcriber._write_outputs(base, second, base + ".mp3", ["json"], chapters=[])
    transcript = next(p for p in later if p.endswith(".json") and not p.endswith(".chapters.json"))

    page = tmp_path / "current.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(page))
    App._save_shareable_page_for(object(), base + ".mp3", transcript)
    html = page.read_text(encoding="utf-8")
    assert "Current agenda." in html
    assert "Unrelated planning notes" in titles.read_text(encoding="utf-8")
    assert "Unrelated planning notes" not in html
