"""An inconclusive slice probe must stop billing without claiming completion."""

import pytest

from core import transcriber
from core.backends import cloud_stt, google_cloud_stt
from core.backends.base import PartialResultError
from tests.core.test_hunt64_cloud_source import cloud_backend


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt])
def test_failed_probe_surfaces_the_paid_prefix_as_partial(tmp_path, monkeypatch, module):
    source = tmp_path / "source.ts"
    source.touch()
    sent = []
    encoded = []

    def encode(path, start, end):
        encoded.append(start)
        chunk = tmp_path / "piece.flac"
        chunk.write_bytes(b"audio" * 2000)
        return str(chunk)

    backend = cloud_backend(monkeypatch, module, encode, sent.append)
    monkeypatch.setattr(transcriber, "get_duration", lambda path: 0.0)
    monkeypatch.setattr(module, "ffprobe_is_usable", lambda: True)
    monkeypatch.setattr(module, "probe_flac_slice", lambda path: None)
    with pytest.raises(PartialResultError) as failure:
        backend.transcribe_to_segments(str(source), duration=0)
    assert encoded == [0.0, 10.0]
    assert len(sent) == 1
    assert [cue["text"] for cue in failure.value.segments] == ["first"]
