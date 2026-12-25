"""Tests for matching and refreshing existing viewer exports."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.dialogs import viewer_exports
from core.writers import elan


@pytest.mark.skipif(os.name != "nt", reason="Windows UNC paths")
@pytest.mark.parametrize("host", ["example", "localhost"])
def test_viewer_updates_elan_with_unc_media(tmp_path, monkeypatch, host):
    media = rf"\\{host}\share\My media #1.mp4"
    # Exercise the real writer and URI round-trip without contacting a share.
    monkeypatch.setattr(elan, "_media_url", lambda path: Path(path).absolute().as_uri())
    original = [{"start": 0, "end": 1, "text": "Before"}]
    changed = [{**original[0], "text": "After"}]
    transcript = str(tmp_path / "sample.json")
    sidecar = tmp_path / "sample.eaf"
    raw = viewer_exports.render_bytes("elan", original, media)
    sidecar.write_bytes(raw)

    scan = viewer_exports.scan_exports(transcript, original, None)
    assert str(sidecar) in scan.synced
    viewer_exports.update_exports(transcript, changed, scan)
    assert sidecar.read_bytes() == viewer_exports.render_bytes("elan", changed, media)


def test_elan_scan_tries_known_media_when_inferred_path_cannot_render(tmp_path, monkeypatch):
    media = str(tmp_path / "sample.wav")
    transcript = str(tmp_path / "sample.json")
    cues = [{"start": 0, "end": 1, "text": "Before"}]
    sidecar = tmp_path / "sample.eaf"
    sidecar.write_bytes(viewer_exports.render_bytes("elan", cues, media))
    render_url = elan._media_url

    def reject_inferred_path(path):
        if path == "bad path":
            raise ValueError("path cannot be rendered")
        return render_url(path)

    monkeypatch.setattr(elan, "_media_url", reject_inferred_path)
    monkeypatch.setattr(viewer_exports, "title_in_export", lambda *_args: "bad path")
    assert viewer_exports.scan_exports(transcript, cues, media).plan[str(sidecar)] == ("elan", media)


@pytest.mark.parametrize("count", [1, 2])
def test_a_pdf_of_an_earlier_version_is_updated(tmp_path, count):
    """Versions up to 2.6 wrote "2 segment(s)" above the text."""
    from core.writers import pdf_writer

    media = str(tmp_path / "talk.wav")
    cues = [{"start": n, "end": n + 1, "text": f"Before {n}"} for n in range(count)]
    changed = [{**cue, "text": "After"} for cue in cues]
    pdf = tmp_path / "talk.pdf"
    raw = pdf_writer.write_bytes(cues, media, old_count=True)
    assert raw != pdf_writer.write_bytes(cues, media)
    pdf.write_bytes(raw)
    transcript = str(tmp_path / "talk.json")
    # Another text in the same old layout is still somebody's own file.
    assert not viewer_exports.scan_exports(transcript, changed, media).plan
    scan = viewer_exports.scan_exports(transcript, cues, media)
    report = viewer_exports.update_exports(transcript, changed, scan)
    assert report.updated and not report.stale
    assert viewer_exports.signature("pdf", pdf.read_bytes()) == viewer_exports.signature(
        "pdf", pdf_writer.write_bytes(changed, media))


def test_the_message_names_an_earlier_version_as_a_reason():
    report = viewer_exports.ExportReport(stale=["talk.pdf"])
    (text, _kind), = viewer_exports.report_notices(report, "talk.json")
    assert "made by an earlier version of the app" in text
