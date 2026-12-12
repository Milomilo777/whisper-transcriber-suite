"""The portable cross-drive link is already occupied by another recording."""
import os
from types import SimpleNamespace

from app.dialogs import share_page
from core.writers import html_transcript


def test_cross_drive_export_does_not_link_an_unrelated_existing_neighbor(tmp_path, monkeypatch):
    work = tmp_path / "work"
    reports = tmp_path / "reports"
    work.mkdir()
    reports.mkdir()
    media = work / "interview.wav"
    media.write_bytes(b"working interview")
    other = reports / media.name
    other.write_bytes(b"unrelated interview")
    assert not media.samefile(other)
    page = reports / "interview.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(page))
    errors = []
    monkeypatch.setattr(share_page.messagebox, "showerror", lambda *a, **kw: errors.append(a))

    def different_drives(path, start):
        raise ValueError("path and start are on different drives")

    paths = SimpleNamespace(**{**vars(os.path), "relpath": different_drives})
    monkeypatch.setattr(html_transcript, "os", SimpleNamespace(**{**vars(os), "path": paths}))
    share_page.save_shareable_page(
        None, segments=[{"start": 0, "end": 1, "text": "Working interview"}],
        media_path=str(media), json_path=str(work / "interview.json"),
    )
    assert not page.exists() or 'src="interview.wav"' not in page.read_text(encoding="utf-8")
    assert errors and not page.exists()
    assert other.read_bytes() == b"unrelated interview"
