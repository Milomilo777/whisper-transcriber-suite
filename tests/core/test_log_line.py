"""Which log messages reach the person (app/domain/log_line.py). No Tk."""
from __future__ import annotations

import types

import pytest

from app.domain.log_line import LogLine, about_file, for_details, for_person, is_logger_line, to_person
from app.services import transcription_service as ts


def test_a_plain_technical_line_stays_in_the_details():
    assert to_person("[file=a.mp3] [12%] 00:00:01 --> 00:00:03 | hello") is None
    assert to_person("Queued: my_failsafe_video.mp4") is None


@pytest.mark.parametrize("message", [
    "Could not start folder watcher: denied", "whisper.cpp model download failed: 404", "Worker error",
])
def test_an_unclassified_failure_is_told_not_hidden(message):
    assert to_person(message) == (message, "problem")


def test_a_classified_line_is_told_in_its_plain_words_and_logged_in_full():
    line = for_person("Saved talk.srt", detail="✓ Burned subtitles → C:/out/talk.srt")
    assert line == "✓ Burned subtitles → C:/out/talk.srt"  # what the log file and the pane get
    assert to_person(line) == ("Saved talk.srt", "info")
    assert to_person(for_person("Settings not saved", problem=True)) == ("Settings not saved", "problem")


def test_a_line_for_the_details_is_not_told_whatever_it_says():
    assert to_person(for_details("Burn-subs failed: exit code 1")) is None


def test_the_file_is_named_once():
    assert about_file("C:/x/talk.mp3", "The audio could not be decoded.") == "talk.mp3: The audio could not be decoded."
    already = "talk.mp3 could not be read as audio or video."
    assert about_file("C:/x/talk.mp3", already) == already


def test_a_failed_job_is_told_with_its_file_and_reason():
    task = types.SimpleNamespace(file_path="C:/x/talk.mp3", error_reason="The audio could not be decoded.")
    line = ts._failed_line(task, "Traceback: av.error.InvalidDataError")
    assert isinstance(line, LogLine)
    assert line == "Traceback: av.error.InvalidDataError"
    assert to_person(line) == ("talk.mp3: The audio could not be decoded.", "problem")


def test_a_line_of_pythons_logging_is_known_from_a_message():
    line = "2026-12-22 23:16:42,063 ERROR core.transcriber decode failed"
    assert is_logger_line(line) and is_logger_line("[file=a.mp3] " + line)
    assert is_logger_line("[task=3 file=talk [id].mp4] " + line)
    assert not is_logger_line("Could not save 2026-12-22 23:16:42,063 ERROR notes.srt")
    assert not is_logger_line("[file=a.mp3] Done in 3.2s")
