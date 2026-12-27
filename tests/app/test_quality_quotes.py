from unittest.mock import Mock

from app.dialogs import transcript_viewer as tv


def test_general_limits_do_not_assume_english():
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._qc_profiles = {"General": "en"}
    v._qc_language_var = Mock()
    v._qc_language_var.get.return_value = "General"
    v._qc_limits_var = Mock()
    v._qc_summary_var = Mock()
    v._qc_tree = Mock()
    v._qc_snapshot = None
    v._quality_key = Mock(return_value=None)
    v._render_quality = Mock()
    v.segments = [dict(start=0, end=2, text="'Hello\"")]
    v.language = "it"
    v._refresh_quality()
    assert not v._qc_issues
    v.language = "en"
    v._refresh_quality()
    issue, = v._qc_issues
    assert tv._quality_message(issue) == tv._("Check the opening and closing quotation marks.")
