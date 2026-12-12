"""A rejected measurement destination must retain all of its data."""

from argparse import Namespace

import pytest

from tools import word_timing_gate as gate


def test_foreign_log_without_final_newline_survives_refusal(tmp_path, monkeypatch):
    output = tmp_path / "results.jsonl"
    original = b'{"session": 1}\n{"text": "final transcript"}'
    output.write_bytes(original)
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.bin").write_bytes(b"fixture")
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"fixture")
    args = Namespace(
        audio=[str(audio)], model_dir=str(model), output=str(output),
        device="cpu", compute_type="int8", language="en", batch_size=1,
        no_vad=False, pairs=1, cold=False,
    )

    def unexpected_child(*args, **kwargs):
        pytest.fail("foreign log must be rejected before any work starts")

    monkeypatch.setattr(gate.subprocess, "run", unexpected_child)
    with pytest.raises(ValueError):
        gate.run(args)
    assert output.read_bytes() == original
