"""Finishing a competing install should leave the shared model available."""
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor, wait

from core import tts_kokoro as kokoro
from tests.core.test_tts_kokoro import _Server, _model_tarball, kokoro_cache


def test_other_windows_successful_kokoro_install_survives(kokoro_cache, monkeypatch):
    folder, install = kokoro_cache
    server = _Server(_model_tarball())
    install(server)
    close = tarfile.TarFile.__exit__
    first = threading.current_thread()
    downloads = []

    def competing_download():
        target = kokoro.download()
        assert kokoro.is_downloaded()
        return (target / "model.onnx").read_bytes()

    def after_unpack(tar, *args):
        result = close(tar, *args)
        # A has closed the archive but has yet to publish the extracted model.
        if threading.current_thread() is first and not downloads:
            downloads.append(pool.submit(competing_download))
            # If an installer lock serialises the calls, let A finish first.
            wait(downloads, timeout=2)
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(tarfile.TarFile, "__exit__", after_unpack)
        try:
            kokoro.download()
        except FileNotFoundError:
            pass  # Losing the race may fail, but the winner's files must survive.
    published, = downloads
    model = published.result()
    assert server.requests == [{}]
    assert kokoro.is_downloaded()
    assert (folder / kokoro.MODEL_NAME / "model.onnx").read_bytes() == model
