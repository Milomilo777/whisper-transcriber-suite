import sys

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin volume flags")
def test_local_download_prefix(tmp_path):
    from core.verified_download import _local_prefix

    partial = tmp_path / "café.part"
    partial.write_bytes(b"part")
    assert _local_prefix(partial, partial.stat())
    (tmp_path / "alias").hardlink_to(partial)
    assert not _local_prefix(partial, partial.stat())


@pytest.mark.parametrize("machine,symbol", [("x86_64", "statfs$INODE64"), ("arm64", "statfs")])
def test_native_flags(monkeypatch, tmp_path, machine, symbol):
    import ctypes
    from types import SimpleNamespace
    from core import paths

    def statfs(name, buf):
        ctypes.c_uint32.from_buffer(buf, 60).value = 0x1000
        ctypes.c_uint32.from_buffer(buf, 64).value = flags
        return 0

    libc = SimpleNamespace()
    monkeypatch.setattr(ctypes, "CDLL", lambda *a, **kw: libc)
    monkeypatch.setattr("platform.machine", lambda: machine)
    setattr(libc, "statfs" if machine == "x86_64" else "statfs$INODE64", statfs)
    flags = 0x1000
    assert not paths.darwin_local_volume(tmp_path)
    setattr(libc, symbol, statfs)
    for flags in (0, 0x9000):
        assert paths.darwin_local_volume(tmp_path) == bool(flags)
