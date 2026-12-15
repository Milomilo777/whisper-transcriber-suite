"""A failed repair may fall back only to weights that are still available."""

import pytest

from core import model_download as md, model_manager as mm
from tests.core.test_model_download import REPO, entry


@pytest.mark.parametrize("host_failed", [False, True])
def test_repair_cannot_claim_installed_after_weights_moved(tmp_path, monkeypatch, host_failed):
    config = {"model": {"name": "fixture", "hf_repo": REPO}, "model_path": str(tmp_path)}
    pinned = entry(**{"config.json": b"{}"})
    weights = tmp_path / "model.bin"
    weights.write_bytes(b"old")
    companion = tmp_path / "config.json.part"
    companion.write_bytes(b"{")
    monkeypatch.setattr(md, "load_manifest", lambda: {REPO: pinned})
    monkeypatch.setattr(mm.offline, "is_offline", lambda: False)
    assert mm._hf_download_unfinished(tmp_path, REPO)

    def transfer(*args, **kw):
        weights.rename(tmp_path / "moved.bin")
        if host_failed:
            raise mm.HuggingFaceDownloadError("transfer failed")
        companion.write_bytes(b"{}")
        companion.replace(tmp_path / "config.json")
        return True

    monkeypatch.setattr(mm, "_download_via_huggingface", transfer)
    with pytest.raises(RuntimeError):
        mm.ensure_model(config)
    assert not weights.exists()
