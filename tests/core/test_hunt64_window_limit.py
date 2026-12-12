"""A bounded unknown-duration plan is not evidence that input ended."""

import numpy as np
import pytest

from core import transcriber
from core.backends import cloud_stt, google_cloud_stt, nvidia_asr
from core.backends.base import PartialResultError
from tests.core.test_hunt64_cloud_source import cloud_backend


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt, nvidia_asr])
@pytest.mark.parametrize("windows", [2, 3])
def test_exhausting_window_budget_is_not_clean_eof(tmp_path, monkeypatch, module, windows):
    source = tmp_path / "day.ts"
    source.touch()
    monkeypatch.setattr(transcriber, "get_duration", lambda path: 0.0)
    if module is nvidia_asr:
        window = 1
        monkeypatch.setattr(module, "UNKNOWN_PLAN_COVERAGE_SECONDS", 2)

        def decode(path, start, end):
            return np.ones(module.TARGET_SR if start < windows else 0, dtype=np.float32)

        monkeypatch.setattr(module, "_decode_window", decode)
        backend = module.NvidiaAsrBackend(config={})
        backend._ready = True
        backend._device = "cpu"
        backend._pipe = lambda *args, **kw: {"text": "first"}
    else:
        window = 480 if module is cloud_stt else module.DEFAULT_CHUNK_SECONDS
        monkeypatch.setattr(module, "MAX_UNKNOWN_DURATION_CHUNKS", 2)
        monkeypatch.setattr(module, "ffprobe_is_usable", lambda: True)
        monkeypatch.setattr(module, "probe_flac_slice", lambda path: True)

        def encode(path, start, end):
            chunk = tmp_path / "piece.flac"
            chunk.write_bytes(b"audio" * 2000 if start < windows * window else b"")
            return str(chunk)

        backend = cloud_backend(monkeypatch, module, encode, lambda audio: None)
    backend._chunk_seconds = window
    progress = []
    try:
        segments, _ = backend.transcribe_to_segments(str(source), duration=0, progress_cb=progress.append)
    except PartialResultError as partial:
        assert windows == 3
        assert 100 not in progress
        assert len(partial.segments) == 2
    else:
        assert len(segments) == windows, "The plan must not silently truncate the input"
