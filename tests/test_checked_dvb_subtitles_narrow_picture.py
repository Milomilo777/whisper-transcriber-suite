"""DVB picture subtitles of a channel that sends 544 or 704 pixels fail after the whole track was read."""
import io
import sys
import threading
import types
from fractions import Fraction

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from core import picture_subtitles as ps  # noqa: E402
from core.media_audio import repair_identity  # noqa: E402


class Rect:
    """What libavcodec's dvbsub decoder returns: a region as wide as the 720 x 576 display."""

    x, y, width, height = 0, 480, 720, 40

    def __init__(self):
        image = Image.new("L", (self.width, self.height), 0)
        draw = ImageDraw.Draw(image)
        draw.rectangle((60, 5, 660, 34), fill=1)
        draw.rectangle((80, 10, 640, 28), fill=2)
        self.planes = [image.tobytes()]


class Frame(list):
    start_display_time, end_display_time = 0, 2000

    def __init__(self, pts, rects):
        super().__init__(rects)
        self.pts = pts


class Packet(bytes):
    size, duration, time_base = 9, 0, Fraction(1, 90000)


def fake_av(width):
    """Stand-in for PyAV: one video stream of this width, one subtitle, one clearing page."""
    frames = [Frame(1_000_000, [Rect()]), Frame(3_000_000, [])]
    context = types.SimpleNamespace(extradata=b"", decode2=lambda packet: frames.pop(0))
    subtitle = types.SimpleNamespace(name="dvbsub", codec_context=context)

    class Streams(list):
        video = [types.SimpleNamespace(width=width, height=576)]

    class Media:
        streams = Streams([None, subtitle])
        duration, start_time = 10_000_000, 0

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return None

        def demux(self, stream):
            return iter([Packet(b"123456789"), Packet(b"123456789")])

    return types.SimpleNamespace(open=lambda *a, **k: Media())


@pytest.mark.parametrize("width", [720, 704, 544])
def test_subtitles_are_saved(tmp_path, monkeypatch, width):
    film = tmp_path / "film.ts"
    film.write_bytes(b"transport stream")
    monkeypatch.setitem(sys.modules, "av", fake_av(width))
    monkeypatch.setattr(ps, "installed", lambda stop: ("tesseract", ["eng"]))
    monkeypatch.setattr(ps, "probe", lambda *a: {"streams": [{
        "index": 1, "codec_type": "subtitle", "codec_name": "dvb_subtitle", "tags": {"language": "eng"}}]})

    def read(folder, exe, langs, lang, rows, stop, reader=None):
        for row in rows:
            Image.open(io.BytesIO(row["png"])).verify()
            row["text"] = "Good evening"

    monkeypatch.setattr(ps, "recognize", read)
    track = ps.Track(1, "eng", "dvb_subtitle", False)
    # Now for 704 and 544: a bare ValueError from publish(), and no file.
    result = ps.extract(film, repair_identity(film), track, threading.Event(), lambda *a: None)
    assert "Good evening" in result.paths[0].read_text(encoding="utf-8")
