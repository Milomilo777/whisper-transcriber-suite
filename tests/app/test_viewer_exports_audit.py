import io
import zipfile

import pytest

from app.dialogs import viewer_exports
from app.dialogs.viewer_exports import signature


def test_signature_robustness():

    assert signature("txt", b"\xef\xbb\xbfhello\nworld") == "hello\nworld"
    assert signature("txt", b"hello\r\nworld\r\n") == "hello\nworld"
    assert signature("txt", b"hello\nworld\n\n\n") == "hello\nworld"

def test_signature_edge_cases():
    assert signature("txt", b"") == ""
    assert signature("txt", b"\r\n\r\n") == ""

    assert signature("txt", b"a\nb") != signature("txt", b"a\nc")
    assert signature("txt", b"\na") != signature("txt", b"a")
    assert signature("txt", b"a ") != signature("txt", b"a")

def test_signature_docx():
    def build_docx(parts):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, content in parts.items():
                z.writestr(name, content)
        return buf.getvalue()

    props = b'<core xmlns:t="http://purl.org/dc/terms/"><t:modified>%s</t:modified></core>'
    first = props % b"2026-01-01T00:00:00Z"
    later = props % b"2026-01-02T00:00:00Z"
    docx1 = build_docx({"word/document.xml": b"text1", "docProps/core.xml": first})
    docx2 = build_docx({"word/document.xml": b"text1", "docProps/core.xml": later})
    docx_changed = build_docx({"word/document.xml": b"text2", "docProps/core.xml": first})
    malformed = build_docx({"word/document.xml": b"text1", "docProps/core.xml": b"broken"})

    assert signature("docx", malformed) is None
    assert signature("docx", docx1) is not None
    assert signature("docx", docx1) == signature("docx", docx2)
    assert signature("docx", docx1) != signature("docx", docx_changed)


@pytest.mark.parametrize("fmt", ["srt", "vtt", "ass"])
def test_flat_subtitle_is_updated_only_when_the_saved_transcript_is_flat(tmp_path, fmt):
    path = tmp_path / "transcript.json"
    subtitle = path.with_suffix(f".{fmt}")
    segments = [{
        "start": 0.0, "end": 3.0, "text": "  First\r\n  second ",
        "words": [{"word": "First", "start": 0.0, "end": 1.0},
                  {"word": "second", "start": 1.0, "end": 2.0}],
    }]
    flat = [{**segments[0], "text": "First second"}]
    legacy = viewer_exports.render_bytes(fmt, flat, "")
    edited = legacy.replace(b"First", b"Edited")
    assert legacy != edited
    subtitle.write_bytes(edited)
    scan = viewer_exports.scan_exports(str(path), segments, "")
    assert str(subtitle) not in scan.synced
    report = viewer_exports.update_exports(str(path), segments, scan)
    assert report.stale == [str(subtitle)]
    assert subtitle.read_bytes() == edited

    subtitle.write_bytes(legacy)
    scan = viewer_exports.scan_exports(str(path), segments, "")
    assert str(subtitle) not in scan.synced
    report = viewer_exports.update_exports(str(path), segments, scan)
    assert report.stale == [str(subtitle)]
    assert subtitle.read_bytes() == legacy

    # An existing flat transcript matching the old export is safe to wrap.
    path.write_bytes(viewer_exports.render_bytes("json", flat, ""))
    scan = viewer_exports.scan_exports(str(path), flat, "")
    assert str(subtitle) in scan.synced
    path.write_bytes(viewer_exports.render_bytes("json", segments, ""))
    report = viewer_exports.update_exports(str(path), segments, scan)
    assert report.updated == [str(subtitle)]
    wrapped = viewer_exports.render_bytes(fmt, segments, "")
    assert wrapped != legacy
    assert subtitle.read_bytes() == wrapped
