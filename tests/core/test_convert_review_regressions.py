"""Regression tests for transcript format imports and JSON exports."""
from __future__ import annotations

import json

import pytest

from core import convert
from core.writers import json_writer


@pytest.mark.parametrize("extension", ["ass", "ssa"])
def test_ass_import_accepts_mixed_case_format_fields(tmp_path, extension):
    source = tmp_path / f"sample.{extension}"
    source.write_text(
        "[Events]\nFormat: layer, sTart, END, Style, NAME, MarginL, MarginR, MarginV, effect, tExT\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,Alice,0,0,0,,Hello, world\n",
        encoding="utf-8",
    )
    assert convert.parse_to_segments(str(source)) == [
        {"start": 1, "end": 2, "text": "Hello, world", "speaker": "Alice"},
    ]


@pytest.mark.parametrize("opening", ["NOTE", "NOTE draft", "NOTE\tdraft"])
def test_vtt_ignores_timing_lines_in_note_blocks(tmp_path, opening):
    source = tmp_path / "sample.vtt"
    source.write_bytes((
        f"WEBVTT\r\n\r\n{opening}\r\n00:00:01.000 --> 00:00:02.000\r\nDraft\r\n\r\n"
        "00:00:03.000 --> 00:00:04.000\r\nNOTE is ordinary cue text here\r\n"
    ).encode("utf-8"))
    assert [cue["text"] for cue in convert.parse_to_segments(str(source))] == [
        "NOTE is ordinary cue text here",
    ]


def test_json_export_skips_non_segments():
    cue = {"start": 0, "end": 1, "text": "Keep"}
    assert json.loads(json_writer.write([None, cue, "stray"])) == [cue]


def test_json_round_trip_keeps_validated_audio_metadata_only():
    cue = {"start": 0, "end": 1, "text": "Keep", "custom": {"source": 1}}
    malformed = {**cue, "audio_track": -1, "audio_repaired": "yes"}
    valid = {**cue, "audio_track": 0, "audio_repaired": True}
    assert json.loads(json_writer.write([malformed, valid], preserve_metadata=True)) == [cue, valid]


@pytest.mark.parametrize("name", ["sample", "sample.transcript"])
def test_import_sniffs_leading_inqscribe_timestamp(tmp_path, name):
    source = tmp_path / name
    source.write_text("[00:00:01.00] First\n[00:00:03.00] Second", encoding="utf-8")
    assert [(cue["start"], cue["text"]) for cue in convert.parse_to_segments(str(source))] == [
        (1, "First"), (3, "Second"),
    ]
