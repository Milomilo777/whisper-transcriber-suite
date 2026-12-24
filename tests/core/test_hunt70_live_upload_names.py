"""Uploads from clients that do not write names the way a browser does."""
from __future__ import annotations

import pytest

from core.server.httpd import extract_upload, scan_multipart_file
from core.server.jobs import _safe_filename


def _body(file_disposition: str) -> bytes:
    """A form as .NET's MultipartFormDataContent writes it: tokens without quotes."""
    return (
        b"--XYZ\r\nContent-Type: text/plain; charset=utf-8\r\n"
        b"Content-Disposition: form-data; name=model\r\n\r\nwhisper-1\r\n"
        b"--XYZ\r\nContent-Disposition: " + file_disposition.encode("utf-8")
        + b"\r\n\r\nDATA\r\n--XYZ--\r\n"
    )


def test_unquoted_form_names_are_read():
    body = _body("form-data; name=file; filename=a.wav; filename*=utf-8''a.wav")
    parts = scan_multipart_file(body, "XYZ")
    assert parts.fields == {"model": "whisper-1"}
    assert parts.filename == "a.wav"
    assert body[parts.file_start:parts.file_end] == b"DATA"
    assert extract_upload(body, "XYZ") == ("a.wav", b"DATA", {"model": "whisper-1"})


def test_extended_file_name_wins_over_the_encoded_word():
    body = _body('form-data; name=file; filename="=?utf-8?B?2LXYr9inLndhdg==?="; '
                 "filename*=utf-8''%D8%B5%D8%AF%D8%A7.wav")
    assert scan_multipart_file(body, "XYZ").filename == "\u0635\u062f\u0627.wav"


def test_a_quoted_file_name_keeps_its_semicolons():
    body = _body('form-data; name="file"; filename="a; name=x; filename*=y.wav"')
    parts = scan_multipart_file(body, "XYZ")
    assert parts.filename == "a; name=x; filename*=y.wav"
    assert "x" not in parts.fields


@pytest.mark.parametrize("name", [
    "\u0939\u093f\u0928\u094d\u0926\u0940 \u092a\u093e\u0920.mp3",  # Hindi vowel signs
    "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35.mp3",  # Thai vowels
    "\u09ac\u09be\u0982\u09b2\u09be.wav",  # Bengali
    "\u0645\u06cc\u200c\u0631\u0648\u0645.mp3",  # Persian zero-width non-joiner
    "\u0645\u064f\u062d\u064e\u0645\u064e\u0651\u062f.mp3",  # Arabic vowel marks
])
def test_letters_keep_their_marks_in_uploaded_names(name):
    assert _safe_filename(name) == name


@pytest.mark.parametrize("name", ["\U0001f3a4\ufe0f.wav", "\u200c\u200d.wav"])
def test_a_name_of_invisible_leftovers_is_replaced(name):
    assert _safe_filename(name).isascii()
