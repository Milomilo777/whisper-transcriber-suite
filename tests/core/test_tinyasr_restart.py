"""Resume a TinyASR partial through the startup history selection."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import _interrupted_checkpoint
from core import transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def test_restart_routes_only_the_owned_tinyasr_prefix(endpoint_case, monkeypatch):
    monkeypatch.setitem(tr.config, "transcribe_backend", "tinyasr")
    original = output_task(endpoint_case)
    original.language = "fa"
    prior = [{"start": 0.0, "end": 1.0, "text": "می‌شود"}]
    tr._write_periodic_checkpoint(original, prior, 1.0, "fa", 0.0, None, periodic=True)

    resumed = output_task(endpoint_case)
    resumed.language = "fa"
    resumed.resume = True
    dispatch = {"owner": resumed.run_id}
    row = {"file_path": resumed.file_path, "run_options": {"checkpoint_dispatch": dispatch}}
    assert _interrupted_checkpoint(row) == ""
    dispatch["owner"] = original.run_id
    receipt = _interrupted_checkpoint(row, resumed)
    assert receipt and receipt == original.published_checkpoint_id
    resumed.resume_from_checkpoint = receipt

    class DecoderReached(Exception):
        pass

    decode = Mock(side_effect=DecoderReached)
    engine = SimpleNamespace(device="cpu", transcribe_to_segments=decode)
    monkeypatch.setattr(tr, "_get_alt_backend", lambda *args: engine)
    with pytest.raises(DecoderReached):
        tr.resume_transcription(resumed)
    decode.assert_called_once()
    assert decode.call_args.args[0] == resumed.file_path
    assert decode.call_args.kwargs["prior"] == prior
