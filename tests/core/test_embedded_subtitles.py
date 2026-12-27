import threading

import pytest

from core import embedded_subtitles as sub


def test_filter():
    rows = [dict(index=i, codec_name=c, codec_type="subtitle", disposition=d)
            for i, (c, d) in enumerate([("ass", {"forced": 1}), ("hdmv_pgs_subtitle", {}),
                                        ("subrip", {}), ("ssa", {"attached_pic": 1})])]
    assert sub.tracks(rows) == [(2, "", "subrip")]


def test_changed_or_cancelled(tmp_path):
    path = tmp_path / "می‌روم.mkv"
    path.write_bytes(b"test")
    stop = threading.Event()
    with pytest.raises(ValueError):
        sub.save(path, (0, 0, 0), (1, "", "ass"), stop)
    stop.set()
    with pytest.raises(InterruptedError):
        sub.run("ffmpeg", [], 1, stop)
    assert not path.with_suffix(".srt").exists()
