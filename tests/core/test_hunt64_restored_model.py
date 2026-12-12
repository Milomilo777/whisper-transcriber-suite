"""A model restored from a backup while downloading must survive publication."""

import os

import pytest

from core import model_download as md, model_manager as mm
from tests.core.test_model_download import REPO, Server, downloader, entry


def test_restored_finished_model_is_not_replaced(tmp_path, monkeypatch):
    final = tmp_path / "model.bin"
    restored = b"locally converted weights"
    with Server() as server:
        local = downloader(server.url)
        transfer = local._verified_transfer

        def transfer_during_restore(*args, **kwargs):
            result = transfer(*args, **kwargs)
            assert not final.exists()
            final.write_bytes(restored)
            return result

        monkeypatch.setattr(local, "_verified_transfer", transfer_during_restore)
        try:
            local.download(REPO, tmp_path, entry())
        except mm.HuggingFaceDownloadError:
            pass  # Declining to replace the restored model is also safe.
    assert final.read_bytes() == restored


def test_model_publication_without_hard_links(tmp_path, monkeypatch):
    def unsupported(*args):
        raise OSError("no hard links")

    monkeypatch.setattr(os, "link", unsupported)
    part, final = tmp_path / "model.bin.part", tmp_path / "model.bin"
    part.write_bytes(b"verified")
    md._publish_model_file(part, final)
    assert not part.exists()
    part.write_bytes(b"replacement")
    with pytest.raises(FileExistsError):
        md._publish_model_file(part, final)
    assert final.read_bytes() == b"verified"
    assert part.read_bytes() == b"replacement"
