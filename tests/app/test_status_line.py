"""The status bar's short line for engine log messages (click-through test 2026-10-21)."""
from __future__ import annotations

import pytest

from app.domain.status_line import MAX_CHARS, problem_line, status_line


@pytest.mark.parametrize("message", [
    "[file=audio.flac] Loop guard: kept 6 identical lines '妈妈的' (avg_logprob=-0.44, "
    "compression_ratio=2.28, no_speech_prob=0.01)",
    "[file=audio.flac] Resume: transcribing tail slice C:\\Users\\x\\partials\\abc.slice.wav",
    "model_path_resolved path=C:\\models\\x source=hub",
    "[file=audio.flac] 2026-12-22 23:16:42,063 WARNING core.transcriber could not read the tag",
    "[file=audio.flac] Task cancelled",  # App.cancel said it already, with how far it got
    "",
    "   ",
])
def test_diagnostics_keep_the_current_status(message):
    assert status_line(message) is None


@pytest.mark.parametrize("message", [
    "[file=audio.flac] GPU at 74 °C, ceiling 75 °C: reducing GPU load to 80%",
    "GPU temperature cooled: full speed restored.",
    "GPU temperature limit inactive: temperature unavailable.",
    "GPU temperature limit inactive: multiple decode devices.",
])
def test_thermal_diagnostics_keep_the_localized_progress_status(message):
    assert status_line(message) is None


def test_a_segment_line_becomes_progress_and_text():
    line = status_line("[file=audio.flac] [12%] 00:01:37 --> 00:01:38 | 我给你")
    assert line == "audio.flac: 12% done — “我给你”"  # quoted: they are the recording's words


def test_a_segment_without_text_or_file_name():
    assert status_line("[ 5%] 00:00:00 --> 00:00:03 | ") == "5% done"


def test_processing_shows_the_file_name_not_the_path():
    assert status_line("[file=audio.flac] Processing: C:/Users/Owner/mixfull/audio.flac") == "Transcribing audio.flac…"
    assert status_line("Processing (nvidia_asr): D:/calls/call 1.m4a") == "Transcribing call 1.m4a…"


def test_other_messages_pass_with_the_file_name():
    assert status_line("Model loaded") == "Model loaded"
    assert status_line("[file=a.mp3] Detected 1 chapter(s) in the transcript.") == \
        "a.mp3: Detected 1 chapter(s) in the transcript."
    assert status_line("sample_clip.srt has no audio track, so there is nothing to transcribe.") == \
        "sample_clip.srt has no audio track, so there is nothing to transcribe."


def test_long_lines_are_cut_to_fit_the_bar():
    long_text = "word " * 100
    for message in (f"[file=x.mp3] [50%] 00:00:00 --> 00:00:09 | {long_text}", long_text,
                    "سلام " * 60):
        line = status_line(message)
        # a segment's words are quoted: the ellipsis sits before the closing quote
        assert line is not None and len(line) <= MAX_CHARS and line.removesuffix("”").endswith("…")


def test_long_words_keep_their_closing_quote():
    line = status_line("[file=audio.flac] [12%] 00:01:37 --> 00:01:38 | " + "word " * 60)
    assert line is not None and len(line) <= MAX_CHARS
    assert line.endswith("…”") and "12% done — “word" in line


@pytest.mark.parametrize("name_len", range(70, 120))
def test_a_long_file_name_never_leaves_an_unclosed_quote(name_len):
    # Every length where the words have little or no room (review of 58aeab8f, 2026-10-21).
    name = ("n" * name_len)[:-4] + ".mp4"
    line = status_line(f"[file={name}] [12%] 00:01:37 --> 00:01:38 | some words here")
    assert line is not None and len(line) <= MAX_CHARS
    assert "“" not in line or line.endswith("”")


def test_the_end_of_a_job_is_said_in_the_interface_language(monkeypatch):
    monkeypatch.setattr("app.domain.status_line._", lambda text, **kw: "<" + text.format(**kw) + ">")
    assert status_line("[file=audio.flac] Done in 3.23s") == "audio.flac: <Done in 3.23s.>"


@pytest.mark.parametrize("message", [
    "[file=a.mp3] [0.00 --> 3.20] the engine failed with an error",  # whisper.cpp, MLX
    "[file=a.mp3] [00:01] we could not find it",
    "[file=a.mp3] [12%] 00:01:37 --> 00:01:38 | WARN: could not",
    "[file=a.mp3] Wrote 2 output file(s): Error handling.srt, Error handling.json",
    "[file=a.mp3] Resume: wrote 1 output file(s): It failed.srt",
    "[file=a.mp3] Recognised text kept until the files are written: C:/x/could not.txt",
    "[file=WARN: failed.mp3] Done in 3.2s",
    "[file=a.mp3] Note: could not write partial checkpoint: disk is busy",
    "WARN:",
    "",
])
def test_the_words_of_a_recording_and_file_names_are_never_a_problem(message):
    assert problem_line(message) is None


@pytest.mark.parametrize("message,shown", [
    ("[file=a.mp3] WARN: The corrections list was not applied (ValueError).",
     "a.mp3: The corrections list was not applied (ValueError)."),
    ("[task=7 file=talk [dQw4w9WgXcQ].mp4] WARN: the file says it is 1:00:00 long, but its sound ends at 0:20:00.",
     "talk [dQw4w9WgXcQ].mp4: The file says it is 1:00:00 long, but its sound ends at 0:20:00."),
    ("[file=a.mp3] WARN: Resume: no checkpoint on disk; falling back to full re-run.",
     "a.mp3: Resume: no checkpoint on disk; falling back to full re-run."),
    ("WARN: partial checkpoints disabled", "Partial checkpoints disabled"),
])
def test_what_the_engine_marked_is_told_with_its_file(message, shown):
    assert problem_line(message) == shown
    assert status_line(message) == shown


def test_a_warning_is_told_in_full_and_cut_only_for_the_status_bar():
    message = "WARN: " + "word " * 60
    whole, short = problem_line(message), status_line(message)
    assert whole is not None and short is not None
    assert len(whole) > MAX_CHARS >= len(short)


def test_a_bracket_in_the_file_name_does_not_hide_the_progress():
    assert status_line("[file=talk [id].mp4] [12%] 00:01:37 --> 00:01:38 | hello") == \
        "talk [id].mp4: 12% done — “hello”"


@pytest.mark.parametrize("text", [
    "Detected 1 chapter(s) in the transcript.",
    "Loading existing Whisper model...",
    "Resumed with the settings it started with; use Re-run to apply new settings",
])
def test_persian_engine_status(text):
    from app import i18n

    before = i18n.current_language()
    try:
        assert i18n.set_language("fa") == "fa"
        line = status_line("[file=می‌روم.wav] " + text)
        assert line and text.split()[0] not in line
    finally:
        i18n.set_language(before)
