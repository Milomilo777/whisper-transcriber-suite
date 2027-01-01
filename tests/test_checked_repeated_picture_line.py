"""One film line that fades, or whose page is sent again, is saved as several cues in a row."""
import sys
import threading
import types
from fractions import Fraction

import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from core import picture_subtitles as ps  # noqa: E402
from core.media_audio import repair_identity  # noqa: E402


def picture():
    image = Image.new("L", (600, 40), 0)
    draw = ImageDraw.Draw(image)
    draw.rectangle((5, 5, 594, 34), fill=1)
    draw.rectangle((20, 10, 580, 28), fill=2)
    return types.SimpleNamespace(x=60, y=480, width=600, height=40, planes=[image.tobytes()])


class Frame(list):
    start_display_time, end_display_time = 0, 0xffffffff  # shown until the next page

    def __init__(self, pts, rects):
        super().__init__(rects)
        self.pts = pts


class Packet(bytes):
    size, duration, time_base = 1, 0, Fraction(1, 90000)


def test_one_line_stays_one_cue(tmp_path, monkeypatch):
    # Stand-in for PyAV: the same page at 1.0, 1.4 and 1.8 s, cleared at 3 s.
    frames = [Frame(1_000_000, [picture()]), Frame(1_400_000, [picture()]), Frame(1_800_000, [picture()]),
              Frame(3_000_000, [])]
    context = types.SimpleNamespace(extradata=b"", decode2=lambda packet: frames.pop(0))
    subtitle = types.SimpleNamespace(name="dvbsub", codec_context=context)

    class Streams(list):
        video = [types.SimpleNamespace(width=720, height=576)]

    class Media:
        streams = Streams([None, subtitle])
        duration, start_time = 10_000_000, 0

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return None

        def demux(self, stream):
            return iter([Packet(b"x")] * 4)

    film = tmp_path / "film.ts"
    film.write_bytes(b"transport stream")
    monkeypatch.setitem(sys.modules, "av", types.SimpleNamespace(open=lambda *a, **k: Media()))
    monkeypatch.setattr(ps, "installed", lambda stop: ("tesseract", ["eng"]))
    monkeypatch.setattr(ps, "probe", lambda *a: {"streams": [{
        "index": 1, "codec_type": "subtitle", "codec_name": "dvb_subtitle", "tags": {"language": "eng"}}]})
    monkeypatch.setattr(ps, "recognize", lambda folder, exe, langs, lang, rows, stop, reader=None: [
        row.update(text="Good evening") for row in rows])
    result = ps.extract(film, repair_identity(film), ps.Track(1, "eng", "dvb_subtitle", False),
                        threading.Event(), lambda *a: None)
    # Now: three cues, 1.0-1.4, 1.4-1.8 and 1.8-3.0.
    assert [(row["start"], row["end"], row["text"]) for row in result.rows] == [(1., 3., "Good evening")]
