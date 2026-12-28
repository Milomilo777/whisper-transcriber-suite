import queue

from core.live import LiveSession
from core.live_dual import DualSession, _Track


def test_waiting_uses_queued_pcm_only(tmp_path, monkeypatch):
    s = LiveSession(str, str(tmp_path), max_pending_chunks=2)
    assert s.waiting_seconds() == 0
    s._chunks.put((1, bytes(8000), 0., 8000))
    s._submit(bytes(48000))
    assert s.waiting_seconds() == 2
    s._submit(bytes(24000))
    assert s.dropped_chunks == 1
    assert s.waiting_seconds() == 2.25
    s._chunks.get_nowait()
    s._busy = True
    assert s.waiting_seconds() == .75
    assert s.discard_pending() == 1
    assert s.discard_pending() == s.waiting_seconds() == 0

    def full(item):
        raise queue.Full

    monkeypatch.setattr(s._chunks, "put_nowait", full)
    s._submit(bytes(64000))
    assert s.waiting_seconds() == 0


def test_waiting_tracks_overlap(tmp_path):
    s = DualSession(str, str(tmp_path))
    assert s.waiting_seconds() == 0
    try:
        for mode, rate, seconds in (("mic", 16000, 2), ("loopback", 48000, 3)):
            t = _Track(str(tmp_path / mode), tmp_path.stat(), mode, s.config)
            s._tracks.append(t)
            t.rate = rate
            t.frames = rate * (seconds + 1)
            t._write(0., rate, False)
            t._write(1., t.frames, True)
        assert s.waiting_seconds() == 3
        s._capture_done.set()
        assert s._take()[0] == 1
        assert s.waiting_seconds() == 2
        assert s.discard_pending() == 1
        assert s.discard_pending() == s.waiting_seconds() == 0
    finally:
        for t in s._tracks:
            t.index.close()
