"""A readable but incomplete model archive should not poison every retry."""
import io
import tarfile

from core import tts_kokoro as kokoro
from tests.core.test_tts_kokoro import _Server, _model_tarball, kokoro_cache


def test_retry_can_replace_incomplete_archive_after_matching_416(kokoro_cache):
    folder, install = kokoro_cache
    remote = _model_tarball()
    server = _Server(remote)
    install(server)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as archive:
        model = tarfile.TarInfo(f"{kokoro.MODEL_NAME}/model.onnx")
        model.size = 1
        archive.addfile(model, io.BytesIO(b"x"))

    # Simulate a restored partial with the remote size but no voice table.
    folder.mkdir(parents=True)
    partial = folder / f"{kokoro.MODEL_NAME}.tar.bz2.part"
    assert len(buf.getvalue()) < len(remote)
    partial.write_bytes(buf.getvalue().ljust(len(remote), b"\0"))
    for _ in range(2):
        try:
            kokoro.download()
            break
        except RuntimeError as exc:
            assert "incomplete" in str(exc)
            assert not partial.exists()
            assert not kokoro.model_dir().exists()
    assert kokoro.is_downloaded(), server.requests
    assert server.requests[-1] == {}
    assert (kokoro.model_dir() / "voices.bin").stat().st_size > 0
