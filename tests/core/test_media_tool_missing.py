"""A deleted or blocked FFprobe is named as a missing part of the app, not as a missing recording."""
from __future__ import annotations

import subprocess

import pytest

from app.services.transcription_service import failure_reason
from core import transcriber


@pytest.mark.parametrize("error", [FileNotFoundError(2, "The system cannot find the file specified"),
                                   PermissionError(13, "Access is denied")])
def test_a_probe_that_cannot_start_is_a_missing_part_of_the_app(tmp_path, monkeypatch, error) -> None:
    talk = tmp_path / "talk.mp3"
    talk.write_bytes(b"x")

    def blocked(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", blocked)
    with pytest.raises(RuntimeError) as caught:
        transcriber.get_duration(str(talk))
    assert str(caught.value) == transcriber.MEDIA_TOOL_MISSING
    assert failure_reason(str(talk), caught.value) == transcriber.MEDIA_TOOL_MISSING
