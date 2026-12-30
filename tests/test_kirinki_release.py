"""Windowless release checks for the Kirinki download and package boundaries."""
import hashlib
from pathlib import Path
import sys
import zipfile

import pytest


@pytest.fixture
def release(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "tools/kirinki"))
    # These scripts import siblings by their short CLI names.
    prior = {key: sys.modules.pop(key, None) for key in ("build", "native", "release")}
    try:
        import release
        yield release
    finally:
        for key, module in prior.items():
            sys.modules.pop(key, None)
            if module is not None:
                sys.modules[key] = module


def test_download_pin(release, tmp_path):
    file = tmp_path / "می‌روم 中文.zip"
    file.write_bytes(b"abc")
    digest = hashlib.sha256(b"abc").hexdigest()
    release.verify(file, 3, digest)
    with pytest.raises(ValueError):
        release.verify(file, 4, digest)
    with pytest.raises(ValueError):
        release.verify(file, 3, digest[::-1])


@pytest.mark.parametrize("portable", [False, True])
def test_packaged_worker(release, tmp_path, monkeypatch, portable):
    monkeypatch.chdir(tmp_path)
    release.WORKER.mkdir(parents=True)
    names = ["run.mjs", "native.mjs", "host.mjs", "rows.mjs", "speech.mjs", "engine.wasm",
             "relaxed.wasm", "threads.wasm", "english.wasm", "LICENSE", "NOTICE", "MODEL-NOTICE",
             "english-LICENSE", "english-NOTICE"]
    names.extend([release.LIB, "native-NOTICE"])
    for name in names:
        (release.WORKER / name).write_bytes(name.encode())
    root = Path("صدا‌ی 中文")
    folder = root / release.WORKER
    folder.mkdir(parents=True)

    def check():
        if portable:
            with zipfile.ZipFile("portable.zip", "w") as archive:
                for item in folder.iterdir():
                    archive.write(item, item.relative_to(root))
        release.check(Path("portable.zip") if portable else root)

    for item in release.WORKER.iterdir():
        (folder / item.name).write_bytes(item.read_bytes())
    check()
    for name in names:
        item = folder / name
        data = item.read_bytes()
        item.unlink()
        with pytest.raises((FileNotFoundError, KeyError, ValueError)):
            check()
        item.write_bytes(b"bad")
        with pytest.raises(ValueError):
            check()
        item.write_bytes(data)
    if not portable:
        monkeypatch.setattr(Path, "is_symlink", lambda path: path == folder / release.LIB)
        with pytest.raises(ValueError):
            check()


def test_release_workflows():
    import yaml

    root = Path(__file__).parents[1]

    def commands(name):
        flow = yaml.safe_load((root / f".github/workflows/{name}.yml").read_text("utf8"))
        return "\n".join(step.get("run", "") for step in flow["jobs"]["build"]["steps"])

    win = commands("windows-installer")
    assert win.index("release.py stage") < win.index("release.py test") < win.index("call build_embed_installer")
    for target in ("embed_build", '"$zip.zip"', "$dir"):
        assert f"release.py check {target}\nif ($LASTEXITCODE" in win
    linux = commands("linux-appimage")
    assert linux.index("release.py stage") < linux.index("build_appimage.sh") < linux.index("release.py check")
    assert "glibc_floor.py" in linux
    script = (root / "platform/linux/build_appimage.sh").read_text("utf8")
    assert script.index("release.py test") < script.index("-m PyInstaller")


def test_failed_fetch_leaves_cache_retryable(release, tmp_path, monkeypatch):
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))

    def transfer(*args):
        args[-2].write_bytes(b"abc")

    monkeypatch.setattr(release, "run", transfer)
    digest = hashlib.sha256(b"abc").hexdigest()
    with pytest.raises(ValueError):
        release.fetch("test", "unused", 3, digest[::-1])
    assert not (tmp_path / "kirinki/test").exists()
    path = release.fetch("test", "unused", 3, digest)
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        release.fetch("test", "unused", 3, digest)


def test_preserve_existing_library(release, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    release.WORKER.mkdir(parents=True)
    existing = release.WORKER / release.LIB
    existing.write_bytes(b"original")
    monkeypatch.setattr(release, "fetch", lambda *args: pytest.fail("should stop before download"))
    with pytest.raises(FileExistsError):
        release.stage(tmp_path)
    assert existing.read_bytes() == b"original"
