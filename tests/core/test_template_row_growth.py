"""Check the first row beyond the Word template with supported python-docx versions."""
import io

import docx
import pytest

from core.writers import smtv_docx_writer as writer


@pytest.mark.parametrize("overflow", [1, 5])
def test_template_growth_keeps_every_segment_in_its_own_row(overflow):
    template = docx.Document(writer.template_path()).tables[0]
    count = len(template.rows) - 2 + overflow
    segments = [{"start": i, "text": f"cue-{i:03}"} for i in range(count)]
    edited = [None, *segments[:2], "invalid", {"text": " "}, *segments[2:]]
    result = docx.Document(io.BytesIO(writer.write_bytes(edited, "clip.wav")))
    rows = result.tables[0].rows[2:]
    assert len(rows) == count
    for number, (row, segment) in enumerate(zip(rows, segments), 1):
        cells = row.cells
        assert cells[0].text == str(number)
        assert cells[2].text.endswith(segment["text"])
        assert not cells[3].text
