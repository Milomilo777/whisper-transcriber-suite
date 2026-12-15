"""Word's core properties include editorial content as well as timestamps."""
import json
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.dialogs import viewer_exports
from core.writers import docx_writer


def test_viewer_save_keeps_manual_docx_description(tmp_path):
    before = [{"start": 0, "end": 1, "text": "draft"}]
    transcript = tmp_path / "talk.json"
    transcript.write_text(json.dumps(before), encoding="utf-8")
    document = tmp_path / "talk.docx"
    document.write_bytes(docx_writer.write_bytes(before, "talk.wav"))
    with ZipFile(document) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    key = "docProps/core.xml"
    root = ET.fromstring(parts[key])
    tag = "{http://purl.org/dc/elements/1.1/}description"
    description = root.find(tag)
    if description is None:
        description = ET.SubElement(root, tag)
    instructions = "Clear quotations with the interviewee before publication."
    description.text = instructions
    parts[key] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    with ZipFile(document, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)

    scan = viewer_exports.scan_exports(str(transcript), before, None)
    assert str(document) not in scan.synced
    after = [{**before[0], "text": "corrected"}]
    transcript.write_text(json.dumps(after), encoding="utf-8")
    viewer_exports.update_exports(str(transcript), after, scan)

    with ZipFile(document) as archive:
        assert ET.fromstring(archive.read(key)).findtext(tag) == instructions
