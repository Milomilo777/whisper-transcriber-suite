"""Reader and reaper races without external processors or special mounts."""
import errno
import os
import sys
import threading
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import _checkpoint as cp, denoise, paths, separator
from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize("error", [errno.ENOSYS, errno.ENOTSUP, errno.ENOLCK, errno.EAGAIN, errno.EACCES])
def test_flock_failure(tmp_path, monkeypatch, error):
    path = tmp_path / "audio.wav"
    path.touch()
    if os.name == "nt":
        # Exercise the Unix branch against real file identities on Windows.
        unix = Mock(wraps=os)
        unix.name = "posix"
        monkeypatch.setattr(paths, "os", unix)
        monkeypatch.setattr(cp, "os", unix)
        monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(LOCK_SH=1, LOCK_EX=2, LOCK_NB=4, flock=None))
    import fcntl

    monkeypatch.setattr(fcntl, "flock", Mock(side_effect=OSError(error, "flock")))
    unsupported = error in (errno.ENOSYS, errno.ENOTSUP, errno.ENOLCK)
    with ExitStack() as stack:
        paths.track_audio_readers(stack)
        if unsupported:
            cp.retain_repair(path, stack)
        else:
            with pytest.raises(OSError):
                cp.retain_repair(path, stack)
    if os.name == "nt":
        # NT cannot unlink an open file. Verify the unlink request here.
        unlink = Mock()
        with monkeypatch.context() as patch:
            patch.setattr(type(path), "unlink", unlink)
            assert paths.remove_idle_audio(path) is unsupported
            assert unlink.call_count == int(unsupported)
    else:
        assert paths.remove_idle_audio(path) is unsupported
        assert path.exists() is not unsupported


windows = pytest.mark.skipif(os.name != "nt", reason="Windows handle sharing")


@windows
def test_stale_marker_and_live_reader(tmp_path):
    path = tmp_path / "repaired-audio-1-abcdefgh.wav"
    path.touch()
    stale = tmp_path / f".{path.name}.reader-abcdefgh"
    stale.touch()
    unrelated = tmp_path / f".{path.name}.reader-notes.txt"
    unrelated.touch()
    with ExitStack() as stack:
        cp.retain_repair(path, stack)
        with cp._repair_lock(tmp_path):
            assert not cp._remove_idle_repair(path)
        assert path.exists()
    with cp._repair_lock(tmp_path):
        assert cp._remove_idle_repair(path)
    assert not stale.exists()
    assert unrelated.exists()


@windows
def test_slow_sweep(tmp_path):
    path = tmp_path / "repair.wav"
    path.touch()
    ready = threading.Event()

    def sweep():
        with cp._repair_lock(tmp_path):
            ready.set()
            threading.Event().wait(1.3)

    worker = threading.Thread(target=sweep)
    worker.start()
    try:
        assert ready.wait(HANG_TIMEOUT)
        with ExitStack() as stack:
            cp.retain_repair(path, stack)
            worker.join()
            with cp._repair_lock(tmp_path):
                assert not cp._remove_idle_repair(path)
        assert paths.remove_idle_audio(path)
    finally:
        worker.join()


@windows
@pytest.mark.parametrize("processor, staged", [(denoise, False), (separator, False), (separator, True)])
def test_peer_publishes_during_render(tmp_path, monkeypatch, processor, staged):
    source = tmp_path / "speech.wav"
    source.write_bytes(b"s" * 8192)
    src = str(source)
    monkeypatch.setattr(processor, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(processor, "is_available", lambda: True)
    with ExitStack() as stack:
        paths.track_audio_readers(stack)

        def write_render(path, value):
            import wave
            with wave.open(str(path), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(value * 8192)

        def publish():
            write_render(target, b"p")
            if processor is separator:
                import hashlib
                target.with_suffix(".sha256").write_bytes(hashlib.sha256(target.read_bytes()).hexdigest().encode())
            paths.retain_audio(target)

        if processor is denoise:
            target = denoise._cached_path(src, "medium")
            profile = SimpleNamespace(snr_db=12, noise_floor_db=-40, window=None)
            monkeypatch.setattr(denoise, "analyze", lambda *a, **kw: profile)
            monkeypatch.setattr(denoise, "verdict", lambda *a: (True, "ok"))

            def render(source, dst, chain, **kwargs):
                with open(dst, "wb") as stream:
                    stream.write(b"d" * 8192)
                publish()
                return True

            monkeypatch.setattr(denoise, "_apply_chain", render)
            result = denoise.denoise_audio(src, level="medium")
        else:
            target = separator._cached_vocals_path(src, separator.DEFAULT_MODEL)

            def separate(source, out_dir, **kwargs):
                write_render(out_dir / "vocals.wav", b"v")
                if not staged:
                    publish()

            if staged:
                replace = os.replace

                def collide(source, dest):
                    if source.endswith(".part"):
                        publish()
                        return replace(source, dest)
                    raise OSError(errno.EXDEV, "cross-device")

                monkeypatch.setattr(separator.os, "replace", collide)
            monkeypatch.setattr(separator, "_run_demucs_cli", separate)
            result = separator.separate_vocals(src)
        assert target.read_bytes()[44:] == b"p" * 8192
        assert result == str(target)
        assert not list(tmp_path.glob("*.part"))
        assert not list(tmp_path.glob("*_orphan_vocals.wav"))
