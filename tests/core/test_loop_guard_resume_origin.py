"""A loop-guard restart inside a resumed tail must keep the tail's file position.

``resume_transcription`` pins the runner's ``language_offset`` to the tail
origin (the saved decode position on the whole-file timeline) so the forced
language audit warns with times a user can find in their media. The restart
callback rewinds into the tail slice, so its decode position is the tail's
origin plus the slice position — not the slice position alone, which would
point hours early in a long file.
"""
from types import SimpleNamespace

import pytest

from core import transcriber as t


def test_restart_keeps_the_resumed_tail_origin(monkeypatch):
    seen: dict[str, float] = {}

    class _Runner:
        language_offset = 480.0  # resume_transcription pins this to the tail origin
        retry_enabled = True

        def transcribe(self, audio, **kwargs):
            seen["language_offset"] = self.language_offset
            return iter([]), SimpleNamespace(language="en")

    monkeypatch.setattr(t, "_slice_audio_from", lambda *_args: "slice.wav")
    restart = t._loop_guard_restart(_Runner(), "tail.wav", {}, 0.0, "en", [])
    list(restart(12.0))
    assert seen["language_offset"] == pytest.approx(492.0), (
        "the restarted decode must sit at the tail origin + the slice position, "
        f"not at the slice position alone (got {seen['language_offset']})"
    )


def test_restart_on_a_fresh_run_keeps_the_whole_file_timeline(monkeypatch):
    seen: dict[str, float] = {}

    class _Runner:
        language_offset = 0.0  # an unresumed whole-file run starts at zero
        retry_enabled = True

        def transcribe(self, audio, **kwargs):
            seen["language_offset"] = self.language_offset
            return iter([]), SimpleNamespace(language="en")

    monkeypatch.setattr(t, "_slice_audio_from", lambda *_args: "slice.wav")
    restart = t._loop_guard_restart(_Runner(), "full.wav", {}, 0.0, "en", [])
    list(restart(30.0))
    assert seen["language_offset"] == pytest.approx(30.0)
