"""A model restored from a backup while downloading must survive publication."""

from core import model_manager as mm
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
