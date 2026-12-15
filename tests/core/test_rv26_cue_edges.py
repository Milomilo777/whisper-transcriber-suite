"""Preserve verified cue boundaries across conversion and viewer edits."""
import json

import pytest

from core import convert, segment_ops as ops


@pytest.mark.parametrize("text, cut", [("123456", 3), ("\u6771 \u4eac", 1)])
def test_converted_viewer_split_joins_as_written(tmp_path, text, cut):
    source = tmp_path / "split.json"
    pair = ops.split_viewer_cue({"start": 0, "end": 2, "text": text}, cut)
    source.write_text(json.dumps(pair), encoding="utf-8")
    converted = convert.convert_file(str(source), "json")
    assert ops.join_viewer_cues(*convert.parse_to_segments(converted))["text"] == text


@pytest.mark.parametrize("flag, index", [("space_before", 1), ("space_after", 0)])
def test_converted_explicit_phrase_space(tmp_path, flag, index):
    source = tmp_path / "phrase.json"
    pair = [{"start": i, "end": i + 1, "text": char} for i, char in enumerate("\u6771\u4eac")]
    pair[index][flag] = True
    source.write_text(json.dumps(pair), encoding="utf-8")
    converted = convert.convert_file(str(source), "json")
    assert ops.join_viewer_cues(*convert.parse_to_segments(converted))["text"] == " ".join(
        cue["text"] for cue in pair
    )


@pytest.mark.parametrize("translation", ["abcdef", "\uac00\ub098"])
def test_edit_retires_translation_edge_without_changing_undo_or_source(translation):
    pair = ops.split_viewer_cue({"start": 0, "end": 2, "text": "1234",
                                 "translation": translation}, 2, 1)
    edited = [{**pair[0], "translation": "Z"}, pair[1]]
    ops.discard_stale_split_edges(edited)
    assert "translation_boundary" not in edited[1]
    assert "translation_continuation" not in edited[1]
    assert ops.join_viewer_cues(*pair)["translation"] == translation
    assert ops.join_viewer_cues(*edited)["text"] == "1234"


def test_convert_filters_invalid_edges_and_private_payloads(tmp_path):
    source = tmp_path / "edited.json"
    pair = ops.split_viewer_cue({"start": 0, "end": 2, "text": "abcdef"}, 3)
    pair[1]["split_boundary"]["extra"] = "private"
    pair[1]["space_before"] = "false"
    pair[1]["private"] = "private"
    source.write_text(json.dumps(pair), encoding="utf-8")
    result = convert.convert_file(str(source), "json", segments=pair)
    with open(result, encoding="utf-8") as stream:
        saved = json.load(stream)
    assert "private" not in json.dumps(saved)
    assert "space_before" not in saved[1]
    assert ops.join_viewer_cues(*saved)["text"] == "abcdef"
    pair[0]["text"] = "edited"
    source.write_text(json.dumps(pair), encoding="utf-8")
    assert "split_boundary" not in convert.parse_to_segments(str(source))[1]
