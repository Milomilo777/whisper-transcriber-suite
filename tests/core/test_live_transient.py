"""A click spanning three 20 ms windows is still too short for recognition."""
import pytest

from core.live import LiveSession


@pytest.mark.parametrize("samples,queued", [(341, 0), (800, 1)])
def test_stop_transient(tmp_path, samples, queued):
    session = LiveSession(lambda _: "", str(tmp_path))
    pcm = bytes(620) + (b"\x20\x4e\xe0\xb1" * 400)[:2 * samples]
    session._segmenter.feed(pcm.ljust(2048, b"\0"))
    session.stop_capture()
    assert session._seq == queued


def test_stop_separated_clicks(tmp_path):
    session = LiveSession(lambda _: "", str(tmp_path))
    session._segmenter.feed((b"\xff\x7f" + bytes(238)) * 8)
    session.stop_capture()
    assert session._seq == 0
