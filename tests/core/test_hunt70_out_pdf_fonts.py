"""The PDF writer finds the Windows fonts for Indic, Ethiopic, Myanmar and Tibetan text."""
from __future__ import annotations

import pytest

pytest.importorskip("reportlab")

from core.writers import pdf_fonts  # noqa: E402


@pytest.mark.parametrize("name", ["Nirmala.ttc", "ebrima.ttf", "mmrtext.ttf", "himalaya.ttf"])
def test_windows_font_file_joins_the_chain(tmp_path, name):
    (tmp_path / name).write_bytes(b"")
    chain = pdf_fonts.build_chain([str(tmp_path)])
    assert [font.path for font in chain.fonts] == [str(tmp_path / name)]  # type: ignore[attr-defined]


def test_nirmala_collection_draws_indic_text_with_its_own_bold(tmp_path):
    from reportlab.pdfbase import pdfmetrics

    index = pdf_fonts._index_fonts(pdf_fonts.font_dirs())
    path = index.get("nirmala.ttc")
    if path is None:
        pytest.skip("Nirmala.ttc is not installed")
    chain = pdf_fonts.build_chain([path.rsplit("\\", 1)[0]])
    for letter in "\u0c24\u0ba4\u09ac\u0a17\u0a97\u0b13\u0c95\u0d2e\u0dc3":
        font = chain.font_for(letter)
        assert font is not None, hex(ord(letter))
    font = chain.font_for("\u0c24")
    assert font is not None
    assert pdfmetrics.getFont(font.bold_name).face.name == b"NirmalaUI-Bold"
