"""A zero-length final must be repairable through the download the UI offers."""

from core import model_download as md, model_manager as mm
from core.hub import model_weights_present
from tests.core.test_model_download import PAYLOAD, REPO, Server, downloader, entry


def test_pinned_download_repairs_empty_weights(tmp_path, monkeypatch):
    config = {"model": {"name": "fixture", "hf_repo": REPO}, "model_path": str(tmp_path)}
    manifest = entry(**{"config.json": b"{}"})
    (tmp_path / "config.json").write_bytes(b"{}")
    weights = tmp_path / "model.bin"
    weights.touch()
    assert not model_weights_present(tmp_path)
    assert md.downloaded_bytes(tmp_path, manifest) == 2  # config.json only
    monkeypatch.setattr(md, "load_manifest", lambda: {REPO: manifest})
    with Server() as server:
        local = downloader(server.url)
        monkeypatch.setattr(md, "ModelDownloader", lambda: local)
        mm.ensure_model(config)
    assert weights.read_bytes() == PAYLOAD
