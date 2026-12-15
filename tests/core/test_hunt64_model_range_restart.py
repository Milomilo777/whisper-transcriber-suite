"""Retain the better prefix if a fresh attempt after HTTP 416 also breaks."""

import pytest

from core import model_manager as mm
from tests.core.test_model_download import PAYLOAD, REPO, Server, downloader, entry


def test_416_then_cut_keeps_previous_valid_prefix(tmp_path):
    part = tmp_path / "model.bin.part"
    original = PAYLOAD[:200000]
    part.write_bytes(original)
    with Server(actions=[{"status": 416}, {"cut": 10000}]) as host:
        with pytest.raises(mm.HuggingFaceDownloadError):
            downloader(host.url).download(REPO, tmp_path, entry())
        assert [header for _, header in host.gets] == ["bytes=200000-", None]
    assert not (tmp_path / "model.bin").exists()
    assert part.read_bytes() == original
