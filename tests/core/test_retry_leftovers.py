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


def test_empty_server(folder, monkeypatch):
    monkeypatch.setattr(lr, "runtime_root", lambda: folder)
    lr.runtime_dir().mkdir()
    exe = lr.runtime_dir() / lr.server_exe_name()
    exe.touch()
    assert lr.installed_server() is None
    src = folder / "new"
    src.mkdir()
    (src / exe.name).write_bytes(b"ok")
    lr._move_into_place(src, exe.parent, folder / "old")
    assert lr.installed_server() == exe and exe.read_bytes() == b"ok"


def test_invalid_program(folder, monkeypatch):
    import errno
    from core import llm

    monkeypatch.setattr(lr, "runtime_root", lambda: folder)
    monkeypatch.setattr(lr, "unsupported_reason", lambda: "")
    lr.runtime_dir().mkdir()
    exe = lr.runtime_dir() / lr.server_exe_name()
    exe.write_bytes(b"bad")

    def probe(*a, **kw):
        if exe.read_bytes() == b"bad":
            raise OSError(errno.ENOEXEC, "format")
        return lr.subprocess.CompletedProcess([], 0, "ok", "")

    def install(**kwargs):
        assert lr.installed_server() is None
        exe.write_bytes(b"good")
        return exe

    monkeypatch.setattr(lr.subprocess, "run", probe)
    monkeypatch.setattr(lr, "install_runtime", install)
    monkeypatch.setattr(llm.verified_download, "download_verified", lambda *a, **kw: None)
    llm.install_local_ai(llm.LocalAIPlan(None, llm.LOCAL_MODELS[0], False))
    assert exe.read_bytes() == b"good"


def test_snapshot(folder, monkeypatch):
    import huggingface_hub
    from core import storage
    from core.backends.nvidia_asr import DEFAULT_MODEL_ID as repo

    monkeypatch.setattr(storage, "selected_root", lambda: folder)
    monkeypatch.setattr(huggingface_hub, "try_to_load_from_cache", lambda *a: None)
    dest = fetch._managed_folder(repo, folder)
    dest.mkdir(parents=True)
    cfg = dest / "config.json"
    weights = dest / "model.safetensors"
    weights.write_bytes(b"data" * 4)
    (dest / ".wts-ready").touch()
    cfg.write_bytes(b"{}")
    assert fetch.transformer_snapshot(repo, folder) == dest
    weights.write_bytes(b"x")
    assert fetch.transformer_snapshot(repo, folder) is None
    weights.write_bytes(b"data" * 4)
    cfg.write_bytes(b"{")
    assert fetch.transformer_snapshot(repo, folder) is None

    def repair(*a, **kw):
        assert kw["force_download"]
        assert not (dest / ".wts-ready").exists()
        cfg.write_bytes(b"{}")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", repair)
    assert fetch.transformer_source(repo) == str(dest)
    assert fetch.transformer_snapshot(repo, folder) == dest
    weights.write_bytes(b"x")
    assert fetch.transformer_snapshot(repo, folder) is None


def test_remaining(folder, monkeypatch):
    from core import hardware, model_manager

    row = fetch.lm.for_language("ru")
    cfg = {"hub_folder": str(folder)}
    dest = Path(fetch.lm.whisper_model_folder(cfg, row))
    dest.mkdir(parents=True)
    monkeypatch.setattr(hardware, "model_fits_ram", lambda *a: True)
    sizes = []
    monkeypatch.setattr(model_manager, "_require_free_space", lambda path, size, what: sizes.append(size))
    total = sum(f.size for f in md.load_manifest()[row.hf_repo].files.values())
    assert not fetch._refusal(row, cfg)
    (dest / "model.bin.part").write_bytes(b"abc")
    assert not fetch._refusal(row, cfg)
    assert sizes == [total, total - 3]
