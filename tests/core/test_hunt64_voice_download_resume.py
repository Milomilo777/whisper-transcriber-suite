"""A cancelled retry must keep the longer prefix when Range is ignored."""
import threading

import pytest

from core import tts_kokoro as kokoro
from tests.core.test_tts_kokoro import _Server, _model_tarball


@pytest.mark.parametrize("after", [0, 3000])
def test_ignored_range_cancel_keeps_the_earlier_prefix(tmp_path, after):
    server = _Server(_model_tarball(), honour_range=False)
    archive = tmp_path / "model.tar.bz2.part"
    prefix = server.body[:8000]
    archive.write_bytes(prefix)
    cancel = threading.Event()
    server.cancel_event = cancel
    server.cancel_after = after

    with pytest.raises(RuntimeError, match="cancelled"):
        kokoro._fetch_archive(server, archive, None, cancel)

    assert server.requests == [{"Range": "bytes=8000-"}]
    assert archive.read_bytes() == prefix
    assert list(tmp_path.iterdir()) == [archive]
