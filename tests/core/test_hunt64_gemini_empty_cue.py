"""Non-speech formatting must not become Gemini transcript content."""

import pytest

from core.backends.cloud_stt import parse_transcript_to_segments


@pytest.mark.parametrize("text", [
    "[00:00.000 --> 00:02.000]",
    "```text\n[00:00.000 --> 00:02.000]\n```",
    "```text\n```",
])
def test_formatting_only_response_has_no_transcript(text):
    assert parse_transcript_to_segments("actual words")[0]["text"] == "actual words"
    assert parse_transcript_to_segments(text) == []
