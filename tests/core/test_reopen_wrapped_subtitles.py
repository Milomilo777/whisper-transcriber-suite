"""A separately edited export can look exactly like an old flat subtitle."""
import pytest

from app.dialogs import viewer_exports as exports
from core import subtitle_qc


@pytest.mark.parametrize("fmt", ["srt", "vtt", "ass"])
def test_reopening_wrapped_transcript_respects_external_unwrap(tmp_path, fmt):
    path = tmp_path / "talk.json"
    subtitle = path.with_suffix("." + fmt)
    first = "We can meet near the library after the last train arrives."
    original = [
        {"start": 0.0, "end": 4.0, "text": first},
        {"start": 5.0, "end": 6.0, "text": "Goodby."},
    ]
    wrapped, count = subtitle_qc.apply_line_breaks(original, subtitle_qc.check_segments(original))
    assert count == 1
    path.write_bytes(exports.render_bytes("json", wrapped, ""))
    subtitle.write_bytes(exports.render_bytes(fmt, wrapped, ""))

    # With the viewer closed, join just the two lines of cue 1 in another editor.
    left, right = wrapped[0]["text"].split("\n")
    separator = r"\N" if fmt == "ass" else "\n"
    text = subtitle.read_text(encoding="utf-8")
    assert left + separator + right in text
    external = text.replace(left + separator + right, first).encode("utf-8")
    subtitle.write_bytes(external)

    # Reopen, correct only cue 2 in the transcript and save.
    opened = exports.segments_from_json(path.read_text(encoding="utf-8"))
    scan = exports.scan_exports(str(path), opened, "")
    corrected = [opened[0], {**opened[1], "text": "Goodbye."}]
    path.write_bytes(exports.render_bytes("json", corrected, ""))
    report = exports.update_exports(str(path), corrected, scan)

    assert subtitle.read_bytes() == external, report
    assert report.stale == [str(subtitle)]
    assert not report.updated
