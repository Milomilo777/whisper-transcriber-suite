"""Check the PDF layout of equivalent Korean input without a desktop."""

import unicodedata

from reportlab.platypus import Paragraph

from core.writers import pdf_writer


def test_pdf_keeps_hangul_syllables_together(monkeypatch, tmp_path):
    text = "우리는 내일 서울에서 만나요. 도서관 앞에서 기다릴게요."
    # Identical timestamps keep the prefix width fixed even with proportional digits.
    cues = [{"start": 0, "end": 2, "text": unicodedata.normalize(form, text)}
            for form in ("NFC", "NFD")]
    rows = []
    bodies = []
    draw = Paragraph.draw

    def record_layout(paragraph):
        plain = paragraph.getPlainText()
        if plain.startswith("[00:00:00] "):
            bodies.append(plain.removeprefix("[00:00:00] "))
            rows.append(len(paragraph.blPara.lines))
        return draw(paragraph)

    monkeypatch.setattr(Paragraph, "draw", record_layout)
    # Keep the rendered pair available in the test directory for visual checks.
    (tmp_path / "hangul.pdf").write_bytes(pdf_writer.write_bytes(cues))
    assert len(rows) == 2
    # Even a narrow font that fits both on one line must get whole syllables.
    assert bodies == [text, text], rows
    assert rows[0] == rows[1], rows


def test_pdf_composes_title_and_speaker_without_changing_source(monkeypatch):
    raw = unicodedata.normalize("NFD", "서울")
    cue = {"start": 0, "end": 1, "speaker": raw, "text": raw}
    drawn = []
    draw = Paragraph.draw

    def record(paragraph):
        drawn.append(paragraph.getPlainText())
        return draw(paragraph)

    monkeypatch.setattr(Paragraph, "draw", record)
    pdf_writer.write_bytes([cue], raw + ".wav")
    assert "서울.wav" in drawn
    assert "[00:00:00] 서울: 서울" in drawn
    assert cue["text"] == cue["speaker"] == raw


def test_pdf_bidi_receives_composed_hangul_and_arabic_marks(monkeypatch):
    seen = []

    def layout(prefix, body, width, measure, engine):
        seen.append(body)
        return [[(prefix, True), (body, False)]], True

    monkeypatch.setattr(pdf_writer.pdf_bidi, "engine", lambda: object())
    monkeypatch.setattr(pdf_writer.pdf_bidi, "layout", layout)
    text = "سَلَام 서울"
    pdf_writer.write_bytes([{"start": 0, "end": 1, "text": unicodedata.normalize("NFD", text)}])
    assert seen == [text]
