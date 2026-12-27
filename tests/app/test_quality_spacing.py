from app.dialogs import transcript_viewer as tv


def test_spacing_advice():
    issue, = tv.subtitle_qc.check_segments([dict(start=0, end=2, text="سلام ،")])
    assert tv._quality_message(issue) == tv._("Check the space before punctuation.")
