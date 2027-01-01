"""A model whose alignment heads name missing decoder layers must never reach CTranslate2's align()."""
import json
import struct

import pytest

be = pytest.importorskip("core.backends.faster_whisper_be")
pytest.importorskip("faster_whisper")

LARGE_V3 = [[7, 0], [10, 17], [12, 18], [13, 12], [16, 1], [17, 14], [19, 11], [21, 4], [24, 1], [25, 6]]


def model_folder(path, layers, heads):
    """The header of a real CTranslate2 file (version 6) with small variables."""
    def text(value):
        return struct.pack("<H", len(value) + 1) + value.encode() + b"\0"

    names = ["encoder/layer_31/ffn/linear_0/weight"]
    names += [f"decoder/layer_{i}/attention/linear_0/weight" for i in range(layers)]
    data = struct.pack("<I", 6) + text("WhisperSpec") + struct.pack("<II", 3, len(names))
    for name in names:
        data += text(name) + struct.pack("<BIIBI", 2, 3, 2, 0, 24) + b"\xff" * 24
    path.mkdir()
    (path / "model.bin").write_bytes(data + struct.pack("<I", 0))
    (path / "config.json").write_text(json.dumps({} if heads is None else {"alignment_heads": heads}), "utf-8")
    return str(path)


def load(monkeypatch, folder):
    calls = []
    monkeypatch.setattr(be._WhisperModel, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(be._WhisperModel, "find_alignment", lambda self, *a, **k: calls.append(a) or [["native"]])
    return be.WhisperModel(folder, device="cpu"), calls


@pytest.mark.parametrize("layers, heads", [(2, LARGE_V3), (2, [[1, 0], [2, 0]]), (4, [[-1, 0]]), (4, [])])
def test_heads_of_missing_layers_never_reach_the_native_call(monkeypatch, tmp_path, layers, heads):
    model, calls = load(monkeypatch, model_folder(tmp_path / "m", layers, heads))
    assert model.find_alignment(None, [[1]], None, 100) == []
    assert not calls


@pytest.mark.parametrize("layers, heads", [(32, LARGE_V3), (2, [[1, h] for h in range(20)]), (2, None)])
def test_valid_heads_are_aligned_as_before(monkeypatch, tmp_path, layers, heads):
    model, calls = load(monkeypatch, model_folder(tmp_path / "m", layers, heads))
    assert model.find_alignment(None, [[1]], None, 100) == [["native"]]
    assert len(calls) == 1


def test_an_unreadable_file_changes_nothing(monkeypatch, tmp_path):
    folder = model_folder(tmp_path / "m", 2, LARGE_V3)
    (tmp_path / "m" / "model.bin").write_bytes(b"\x06\0")
    model, calls = load(monkeypatch, folder)
    assert model.find_alignment(None, [[1]], None, 100) == [["native"]]


def test_the_text_survives_without_word_times(monkeypatch, tmp_path):
    model, _calls = load(monkeypatch, model_folder(tmp_path / "m", 2, LARGE_V3))
    model.frames_per_second = 100
    group = [dict(start=0.0, end=4.0, tokens=[1, 2], seek=0)]

    class Tokenizer:
        eot = 50257
        language_code = "ja"

        def decode(self, tokens):
            return "x" * len(tokens)

    model.add_word_timestamps([group], Tokenizer(), None, 400, "", "", 0.0)
    assert [(s["start"], s["end"], s["tokens"], s["words"]) for s in group] == [(0.0, 4.0, [1, 2], [])]
