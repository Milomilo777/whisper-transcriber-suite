"""A cancelled retry must keep the longer prefix when Range is ignored."""
import threading

import pytest

from core import tts_kokoro as kokoro
from tests.core.test_tts_kokoro import _Server, _model_tarball


def test_ignored_range_cancel_keeps_the_earlier_prefix(tmp_path):
    server = _Server(_model_tarball(), honour_range=False)
    archive = tmp_path / "model.tar.bz2.part"
    prefix = server.body[:8000]
    archive.write_bytes(prefix)
    cancel = threading.Event()
    server.cancel_event = cancel
    server.cancel_after = 0  # Cancellation as the first replacement chunk arrives.

    with pytest.raises(RuntimeError, match="cancelled"):
        kokoro._fetch_archive(server, archive, None, cancel)

    assert server.requests == [{"Range": "bytes=8000-"}]
    assert archive.read_bytes() == prefix
