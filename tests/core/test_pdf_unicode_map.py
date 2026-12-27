import re
import zlib

import pytest


def test_pdf_unicode_map():
    pytest.importorskip("reportlab")
    from core.writers import pdf_writer

    pdf = pdf_writer.write_bytes([dict(start=0, end=1, text="A😀𝑥𝄞")])
    maps = []
    for stream in re.findall(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        try:
            stream = zlib.decompress(stream)
        except zlib.error:
            pass
        if b"beginbfchar" in stream:
            maps.append(stream)
    if not maps:
        pytest.skip("No embedded TrueType fonts")
    assert not re.search(rb"<[0-9A-Fa-f]{5,6}>", b"".join(maps))
    assert b"<0041>" in b"".join(maps)


def test_supplementary_mapping():
    from core.writers.pdf_fonts import _unicode_map

    assert _unicode_map("<0041> <1F600> <1D11E>") == "<0041> <D83DDE00> <D834DD1E>"
