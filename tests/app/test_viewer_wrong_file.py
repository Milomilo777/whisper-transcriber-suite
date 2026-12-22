"""A file picked under "All files" that is not JSON gets an answer, not an empty window."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv

PICK = "Pick the .json file next to your audio or video"


@pytest.fixture
def opened(monkeypatch):
    """What open_viewer builds and says; nothing is shown."""
    box = SimpleNamespace(errors=[], viewer=Mock())
    monkeypatch.setattr(tv.messagebox, "showerror", lambda title, text, **_kw: box.errors.append(text))
    monkeypatch.setattr(tv, "TranscriptViewer", box.viewer)
    box.open = lambda path: tv.open_viewer(SimpleNamespace(winfo_children=lambda: []), str(path))
    return box


@pytest.mark.parametrize("name, data", [
    ("talk.srt", b"1\n00:00:00,000 --> 00:00:02,000\nHello\n"),
    ("talk.docx", b"PK\x03\x04\xb8\x00\x00"),
    ("talk.txt", b"[Music]\nHello there\n"),
    ("talk.md", "[موسیقی] سلام".encode("utf-16")),
    ("talk.wav", b"RIFF\x24\xb8\x00\x00WAVE"),
    ("empty.txt", b""),
])
def test_a_file_that_is_not_json_opens_no_window(opened, tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    assert opened.open(tmp_path / name) is None
    opened.viewer.assert_not_called()
    assert len(opened.errors) == 1 and PICK in opened.errors[0]
    assert "line 1" not in opened.errors[0] and "codec" not in opened.errors[0]


@pytest.mark.parametrize("name, data", [
    ("talk.json", b"[]"),
    ("talk.JSON", b'[{"start": 0.0, "te'),  # damaged: the viewer says it could not be read
    ("talk.txt", b"\xef\xbb\xbf \n" + json.dumps([{"start": 0, "end": 1, "text": "hi"}]).encode()),
])
def test_json_goes_to_the_viewer_whatever_its_name(opened, tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    opened.open(tmp_path / name)
    opened.viewer.assert_called_once()
    assert opened.errors == []


def test_a_long_recording_is_not_read_into_memory(tmp_path, monkeypatch):
    path = tmp_path / "talk.wav"
    path.write_bytes(b"RIFF" + b"\x00" * 5_000_000)
    monkeypatch.setattr(tv.json, "loads", Mock(side_effect=AssertionError("parsed")))
    assert tv._is_json_file(str(path)) is False


def test_a_damaged_transcript_says_it_could_not_be_read(tmp_path, monkeypatch):
    path = tmp_path / "talk.json"
    path.write_text('[{"start": 0.0, "te', encoding="utf-8")
    said = Mock()
    monkeypatch.setattr(tv.messagebox, "showerror", said)
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._load_segments()
    assert "Could not read" in said.call_args.args[1] and PICK not in said.call_args.args[1]
