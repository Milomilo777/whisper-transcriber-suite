"""Exercise model trust, opt-in installation and line recognition without a network."""
import hashlib
from threading import Event

import pytest

from core import offline, picture_reader as reader, picture_subtitles as pic, verified_download as vd


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(reader, "model_dir", lambda: tmp_path)
    monkeypatch.setitem(reader.PINS, "en", (4, hashlib.sha256(b"good").hexdigest()))
    return tmp_path / "en_PP-OCRv5_rec_mobile.onnx"


def test_pins(model, monkeypatch):
    assert reader.download_mb("eng") == 1
    assert reader.download_mb("jpn") == reader.download_mb("chi_tra") == 17
    assert reader.download_mb("../eng") == 0
    assert set(reader.model_files()) >= {model, vd.part_path(model)}
    calls = []
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    monkeypatch.setattr(vd, "download_verified", lambda *a, **kw: calls.append((a, kw)))
    stop = Event()
    reader.install("eng", stop, print)
    ((url, dest), kw), = calls
    assert dest == model and url.endswith("/v3.10.0/onnx/PP-OCRv5/rec/" + model.name)
    assert (kw["size"], kw["sha256"]) == reader.PINS["en"]
    assert kw["cancel_event"] is stop and kw["progress_cb"] is print


def test_no_implicit_download(model, monkeypatch):
    monkeypatch.setattr(vd, "download_verified", lambda *a, **kw: pytest.fail("download"))
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    with pytest.raises(offline.OfflineModeError):
        reader.install("eng", Event(), print)
    for data in (None, b"bad", b"evil", b"good"):
        if data:
            model.write_bytes(data)
        assert reader.verified("eng") == (data if data == b"good" else None)


def test_script():
    assert reader.logical("موریم رگيد", "fas") == "دیگر می\u200cروم"
    assert reader.logical("زیم", "fas") == "میز"
    assert reader.logical("123 ابحرم", "ara") == "مرحبا 123"
    assert reader.logical("EXIT", "fas") == "EXIT"
    for lang, text in [("vie", "Việt"), ("tha", "ไทย"), ("chi_sim", "字幕"), ("eng", "ABC")]:
        assert reader.logical(text, lang) == text
        assert reader.download_mb(lang)


def test_cache_and_cancel(tmp_path):
    calls = []
    def read(row):
        calls.append(row)
        return "new", True
    row = dict(png=b"png", vertical=False, multi=False, doubtful=False)
    pic.recognize(tmp_path, "", [], "eng", [row], Event(), read)
    assert row["text"] == "new" and row["doubtful"]
    pic.recognize(tmp_path, "", [], "eng", [row], Event(), read)
    assert len(calls) == 1
    stop = Event()
    stop.set()
    with pytest.raises(InterruptedError):
        pic.recognize(tmp_path, "", [], "eng", [dict(row, png=b"b")], stop, read)
    assert len(calls) == 1


def test_model_move(tmp_path):
    from core import storage
    folder = tmp_path / "models/picture-subtitles"
    folder.mkdir(parents=True)
    assert storage._sources(tmp_path, tmp_path / "models", False)[folder] == folder.relative_to(tmp_path)
    assert all(path.parent == folder for path in reader.model_files(folder))


@pytest.mark.parametrize("failure", ["timeout", "malformed", "missing", "language", "cancel"])
def test_reader_fallback(model, monkeypatch, failure):
    import subprocess
    source = model.with_suffix(".mkv")
    source.write_bytes(b"film")
    streams = [dict(index=1, codec_name="hdmv_pgs_subtitle", codec_type="subtitle")]
    track, = pic.tracks(streams)
    monkeypatch.setattr(pic, "probe", lambda *_: dict(streams=streams))
    def installed(*args):
        if failure == "timeout":
            raise subprocess.TimeoutExpired("ocr", 1)
        if failure == "missing":
            raise pic.MissingOCR
        if failure == "cancel":
            raise InterruptedError
        return "ocr", ["fra" if failure == "language" else "eng"]
    monkeypatch.setattr(pic, "installed", installed)
    monkeypatch.setattr(pic, "command", lambda *_: "")
    monkeypatch.setattr(pic, "user_cache_dir", lambda: model.parent)
    monkeypatch.setattr(pic, "_frames", lambda *_: iter([
        (1, 3, 7, (800, 600), True, [(b"a", 8, 12, 31, 10, False)]),
    ]))
    args = source, pic.repair_identity(source), track, Event(), lambda *a: None
    if failure == "cancel":
        with pytest.raises(InterruptedError):
            pic.extract(*args)
        return
    with pytest.raises(pic.MissingOCR):
        pic.extract(*args)
    model.write_bytes(b"good")
    monkeypatch.setattr(reader, "Reader", lambda *_: lambda row: ("read", False))
    assert pic.extract(*args).rows[0]["text"] == "read"


def test_threshold():
    assert reader.uncertain([.49] + [.995]*20)
    assert reader.uncertain([.85, .85])
    assert not reader.uncertain([.60] + [.995]*20)
    assert reader.uncertain([])


def test_neutral_sign():
    for sign in ("EXIT!", "OPEN (24h)", "50% OFF"):
        assert reader.logical(sign, "fas") == sign


def test_resume_and_disk(model, monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    monkeypatch.setattr(offline, "is_offline", lambda: False)
    stop = Event()
    ranges = []

    def fetch(req, **kwargs):
        offset = req.get_header("Range")
        ranges.append(offset)
        data = BytesIO(b"od" if offset else b"go")
        data.status = 206 if offset else 200
        data.headers = {"Content-Range": "bytes 2-3/4"} if offset else {}
        return data

    monkeypatch.setattr(vd._opener, "open", fetch)
    with monkeypatch.context() as low:
        low.setattr(vd.shutil, "disk_usage", lambda *_: SimpleNamespace(free=0))
        with pytest.raises(vd.DownloadError):
            reader.install("eng", stop, print)
    assert not ranges
    with pytest.raises(vd.DownloadCancelled):
        reader.install("eng", stop, lambda *_: stop.set())
    assert not model.exists() and vd.part_path(model).read_bytes() == b"go"
    reader.install("eng", Event(), lambda *_: None)
    assert ranges == [None, "bytes=2-"] and reader.verified("eng") == b"good"


def test_bad_sha(model, monkeypatch):
    from io import BytesIO

    monkeypatch.setattr(offline, "is_offline", lambda: False)

    def fetch(*args, **kwargs):
        data = BytesIO(b"evil")
        data.headers = {}
        return data
    monkeypatch.setattr(vd._opener, "open", fetch)
    with pytest.raises(vd.DownloadError):
        reader.install("eng", Event(), print)
    assert not model.exists()


def test_vertical_and_multi():
    import io
    from PIL import Image

    image = Image.new("L", (32, 70), 255)
    image.paste(0, (0, 0, 32, 31))
    image.paste(80, (0, 39, 32, 70))
    png = io.BytesIO()
    image.save(png, "PNG")
    obj = reader.Reader.__new__(reader.Reader)
    obj.line = lambda im: ("line" if im.width < 40 else "upright", False)
    assert obj(dict(png=png.getvalue(), vertical=True, multi=True)) == ("upright", False)
    assert obj(dict(png=png.getvalue(), vertical=False, multi=True)) == ("line\nline", True)


def test_cache_separates_engines(tmp_path, monkeypatch):
    row = dict(png=b"png", vertical=False, multi=False, doubtful=False)
    pic.recognize(tmp_path, "", [], "eng", [row], Event(), lambda _: ("new", False))
    monkeypatch.setattr(pic, "command", lambda *_: "1\t1\t\n5\t1\t1\t1\t1\t0\t1\t2\t3\t4\t99\told")
    pic.recognize(tmp_path, "ocr", ["eng"], "eng", [row], Event())
    assert row["text"] == "old"
