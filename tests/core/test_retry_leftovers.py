from pathlib import Path

import pytest

from core import language_model_fetch as fetch, llama_runtime as lr, model_download as md, optional_deps


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(md, "MANIFEST_PATH", Path(md.__file__).with_name("model_manifest.json"))
    path = tmp_path / "مدل‌من 中文"
    path.mkdir()
    return path


@pytest.mark.parametrize("bad", [b"bad", b"\x06\0\0\0\x0c\0Wh"])
def test_pinned_rescue(folder, bad, monkeypatch):
    import hashlib

    pin = md.load_manifest()["Systran/faster-whisper-tiny"]
    data = b"\x07\0\0\0complete"
    pin.files.clear()
    pin.files["model.bin"] = md.FileInfo(len(data), hashlib.sha256(data).hexdigest())
    final = folder / "model.bin"
    final.write_bytes(bad)
    assert not md.model_complete(folder, pin)
    assert md.downloaded_bytes(folder, pin) == 0
    part = folder / "model.bin.part"
    part.write_bytes(data)
    original = Path.open

    def locked(path, *a, **kw):
        if path == final:
            raise PermissionError
        return original(path, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", locked)
        md._weights_complete.cache_clear()
        with pytest.raises((md.mm.ModelDestinationNotWritable, md.mm.HuggingFaceDownloadError)):
            md.ModelDownloader().download("Systran/faster-whisper-tiny", folder, pin)
    assert part.read_bytes() == data and final.read_bytes() == bad
    assert md.ModelDownloader(hosts=["http://127.0.0.1:1"]).download("Systran/faster-whisper-tiny", folder, pin)
    assert final.read_bytes() == data and md.model_complete(folder, pin)
    assert not list(folder.glob('*.bak'))  # the cut-off weights do not keep their gigabytes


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
    header = b'{"w":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}  '
    complete = len(header).to_bytes(8, "little") + header + bytes(4)
    weights.write_bytes(complete)
    (dest / ".wts-ready").touch()
    cfg.write_bytes(b"{}")
    assert fetch.transformer_snapshot(repo, folder) == dest
    weights.write_bytes(b"x")
    assert fetch.transformer_snapshot(repo, folder) is None
    weights.write_bytes(complete)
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


def _weights(version=6):
    import struct

    def name(s):
        return struct.pack("<H", len(s) + 1) + s + b"\0"

    header = struct.pack("<I", version)
    if version >= 2:
        header += name(b"WhisperSpec") + struct.pack("<I", 99)
    tensor = name(b"encoder/weight") + struct.pack("<BIBI", 1, 3, 2, 3 if version < 4 else 6) + b"abcdef"
    aliases = struct.pack("<I", 1) + name(b"y") + name(b"encoder/weight") if version >= 3 else b""
    return header + struct.pack("<I", 2) + tensor * 2 + aliases


@pytest.mark.parametrize("version", range(1, 7))
def test_weight_table(folder, version):
    pin = md.load_manifest()["Systran/faster-whisper-tiny"]
    path = folder / "model.bin"
    data = _weights(version)
    path.write_bytes(data)
    assert md.model_complete(folder, pin)
    for i in range(1, len(data)):
        path.write_bytes(data[:i])
        assert not md.model_complete(folder, pin), i


def test_weight_cache(folder, monkeypatch):
    import os

    path = folder / "model.bin"
    data = _weights()[:-1]
    future = b"future" + data[6:]

    def check(body, offset, expected, target=path):
        target.write_bytes(body)
        os.utime(target, (1700000000 + offset,) * 2)
        if target != path:
            target.replace(path)
        assert md.weights_match(folder) is expected

    def denied(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as patch:
        path.write_bytes(data)
        patch.setattr(Path, "open", denied)
        assert md.weights_match(folder)
    check(future, 0, True)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", lambda *a, **kw: pytest.fail("rescanned"))
        assert md.weights_match(folder)
    check(data, 0, False, folder / "replacement")
    check(future, 2, True)
    check(_weights(), 0, True)


def test_offline_weights(folder, monkeypatch):
    from app.offline_text import shown_error
    from core import transcriber as tr

    cfg = {"model": md.mm.MODEL_REGISTRY["tiny"], "model_path": str(folder)}
    monkeypatch.setattr(md.offline, "is_offline", lambda: True)
    monkeypatch.setattr(tr, "config", cfg)
    path = folder / "model.bin"
    path.write_bytes(_weights())
    assert md.mm.ensure_model(cfg) == str(folder)
    path.write_bytes(_weights()[:-1])
    with pytest.raises(RuntimeError, match="damaged .*model.bin") as error:
        md.mm.ensure_model(cfg)
    assert "damaged" in shown_error(error.value)
    assert "damaged" in shown_error(str(error.value))
    monkeypatch.setattr(tr, "_load_whisper_model_self_healing", lambda *a: pytest.fail("loaded"))
    assert not tr.load_existing_model()
    assert "damaged (model.bin" in tr.MODEL_ERROR


@pytest.mark.parametrize("resume", [True, False])
def test_stale_hub(folder, monkeypatch, resume):
    cfg = {"model": {"name": "custom", "hf_repo": "user/custom"}, "model_path": str(folder)}
    path = folder / "model.bin"
    if resume:
        path.write_bytes(_weights())
        monkeypatch.setattr(md.mm, "_hf_download_unfinished", lambda *a: True)

    def stale(*a, **kw):
        path.write_bytes(_weights()[:-1])
        return not resume

    monkeypatch.setattr(md.mm, "_download_via_huggingface", stale)
    with pytest.raises(RuntimeError, match="failed"):
        md.mm.ensure_model(cfg)


@pytest.mark.parametrize("cancel", [False, True])
def test_interrupted_repair(folder, monkeypatch, cancel):
    import errno
    import threading
    from tests.core.test_model_download import entry, REPO

    data = _weights()
    pin = entry(data)
    final = folder / "model.bin"
    final.write_bytes(data[:-1])
    (folder / "model.bin.part").write_bytes(data)
    event = threading.Event()

    def interrupt(*args):
        if cancel:
            event.set()
        else:
            raise OSError(errno.ENOSPC, "full")

    with monkeypatch.context() as patch:
        patch.setattr(md.mm, "_require_free_space", interrupt)
        downloader = md.ModelDownloader(hosts=["http://127.0.0.1:1"])
        if cancel:
            assert not downloader.download(REPO, folder, pin, cancel_event=event)
        else:
            with pytest.raises(md.mm.HuggingFaceDownloadError):
                downloader.download(REPO, folder, pin)
    assert md.ModelDownloader(hosts=["http://127.0.0.1:1"]).download(REPO, folder, pin)
    assert final.read_bytes() == data
    assert not list(folder.glob("*.bak"))


@pytest.mark.parametrize("interrupted", [True, False])
def test_repair_keeps_replacement(folder, monkeypatch, interrupted):
    from tests.core.test_model_download import entry, REPO

    data = _weights()
    final = folder / "model.bin"
    final.write_bytes(data[:-1])
    (folder / "model.bin.part").write_bytes(data)
    replacement = folder / "restored"
    replacement.write_bytes(b"personal file")

    def restore(*args):
        replacement.replace(next(folder.glob("*.bak"), final))
        if interrupted:
            raise OSError("full")

    monkeypatch.setattr(md.mm, "_require_free_space", restore)
    try:
        md.ModelDownloader(hosts=["http://127.0.0.1:1"]).download(REPO, folder, entry(data))
    except md.mm.HuggingFaceDownloadError:
        pass
    assert not final.exists() or final.read_bytes() == data
    assert any(p.read_bytes() == b"personal file" for p in folder.glob("*.bak"))


@pytest.mark.parametrize("interrupt", [True, False])
def test_rewritten_backup(folder, monkeypatch, interrupt):
    import os
    import time
    from tests.core.test_model_download import entry, REPO

    data = _weights()
    final = folder / "model.bin"
    final.write_bytes(data[:-1])
    (folder / "model.bin.part").write_bytes(data)
    other = b"x" * (len(data) - 1)

    def edit(*args):
        backup, = folder.glob("*.bak")
        stamp = backup.stat()
        time.sleep(.04)
        backup.write_bytes(other)
        os.utime(backup, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if interrupt:
            raise OSError("full")

    monkeypatch.setattr(md.mm, "_require_free_space", edit)
    downloader = md.ModelDownloader(hosts=["http://127.0.0.1:1"])
    if interrupt:
        with pytest.raises(md.mm.HuggingFaceDownloadError):
            downloader.download(REPO, folder, entry(data))
    else:
        assert downloader.download(REPO, folder, entry(data))
    assert [p.read_bytes() for p in folder.glob("*.bak")] == [other]
