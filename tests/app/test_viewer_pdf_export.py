"""Save rebuilds the PDF next to the transcript, and only a PDF that is really ours."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("reportlab")

from app.dialogs import viewer_exports as ve
from core.writers import get_binary_writer, get_writer

NAMES = ["talk (1).mp4", "Café – Größe.mp3", "گفتگو.mp3", "a \\ b).mp3", "short.mp3"]


def _segments(text="Hello world"):
    return [{"start": 0.0, "end": 1.0, "text": text}, {"start": 1.0, "end": 2.0, "text": "سلام دنیا"}]


def _saved(tmp_path, media):
    path = tmp_path / "talk.json"
    path.write_text(get_writer("json")(_segments(), ""), encoding="utf-8")
    (tmp_path / "talk.pdf").write_bytes(get_binary_writer("pdf")(_segments(), media))
    return str(path)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("media_known", [True, False])
def test_an_edit_reaches_the_pdf(tmp_path, name, media_known):
    json_path = _saved(tmp_path, name)
    segments = json.loads((tmp_path / "talk.json").read_text("utf-8"))
    scan = ve.scan_exports(json_path, segments, name if media_known else None)
    edited = _segments("Edited line")
    report = ve.update_exports(json_path, edited, scan)
    pdf = tmp_path / "talk.pdf"
    assert report.updated == [str(pdf)] and not report.old_text_files()
    wanted = get_binary_writer("pdf")(edited, name)
    assert ve.signature("pdf", pdf.read_bytes()) == ve.signature("pdf", wanted)
    # Saving again matches the file Save wrote.
    assert ve.update_exports(json_path, _segments("Again"), scan).updated == [str(pdf)]


@pytest.mark.parametrize("raw", [b"", b"not a pdf", b"%PDF-1.4 other", None])
def test_another_pdf_stays(tmp_path, raw):
    json_path = _saved(tmp_path, "talk.mp4")
    pdf = tmp_path / "talk.pdf"
    if raw is None:  # one letter differs
        raw = get_binary_writer("pdf")(_segments("Hello worlb"), "talk.mp4")
    pdf.write_bytes(raw)
    scan = ve.scan_exports(json_path, _segments(), "talk.mp4")
    report = ve.update_exports(json_path, _segments("Edited"), scan)
    assert not report.updated and report.old_text_files() == [str(pdf)] and pdf.read_bytes() == raw
    assert any(kind == "warning" and "talk.pdf" in text for text, kind in ve.report_notices(report, json_path))
