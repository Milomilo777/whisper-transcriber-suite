from pathlib import Path

import pytest

from core import language_model_fetch as fetch, llama_runtime as lr, model_download as md, optional_deps


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(md, "MANIFEST_PATH", Path(md.__file__).with_name("model_manifest.json"))
    path = tmp_path / "مدل‌من 中文"
    path.mkdir()
    return path


def test_pinned_rescue(folder):
    import hashlib

    pin = md.load_manifest()["Systran/faster-whisper-tiny"]
    data = b"complete"
    pin.files.clear()
    pin.files["model.bin"] = md.FileInfo(len(data), hashlib.sha256(data).hexdigest())
    final = folder / "model.bin"
    final.write_bytes(b"bad")
    assert not md.model_complete(folder, pin)
    assert md.downloaded_bytes(folder, pin) == 0
    part = folder / "model.bin.part"
    part.write_bytes(data)
    assert md.ModelDownloader(hosts=["http://127.0.0.1:1"]).download("Systran/faster-whisper-tiny", folder, pin)
    assert final.read_bytes() == data and md.model_complete(folder, pin)


@pytest.mark.parametrize("feature", ["voice_clone", "alignment"])
def test_namespace(folder, monkeypatch, feature):
    pkg = folder / optional_deps.FEATURES[feature][0]
    pkg.mkdir()
    monkeypatch.setattr(optional_deps, "activate", lambda: None)
    monkeypatch.setattr("sys.path", [str(folder)])
    assert not optional_deps.is_available(feature)
    (pkg / "__init__.py").touch()
    assert optional_deps.is_available(feature)
