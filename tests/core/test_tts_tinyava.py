"""Offline coverage for the tiny-ava frontend, install and job path."""
import hashlib
import threading
import wave

import pytest

from core import synthetic_audio, tts_job, tts_plan, tts_tinyava as ava


@pytest.mark.parametrize("source,spoken", [
    ("۰ ١٢ 23", "صفر دوازده بیست و سه"),
    ("12.5%", "دوازده ممیز پنج درصد"),
    ("۸۵٫۰۵ ٪", "هشتاد و پنج ممیز صفر پنج درصد"),
    ("ساعت ۰۹:۰۳ و 12:00", "ساعت نه و سه دقیقه و دوازده"),
    ("۱۴۰۵/03/۲۱", "هزار و چهارصد و پنج، سه، بیست و یک"),
    ("۲هزار", "دو هزار"),
    ("می‌روم Hello", "می‌روم Hello"),
    ("1,250,000", "یک میلیون و دویست و پنجاه هزار"),
])
def test_numbers(source, spoken):
    assert ava.numbers(source) == spoken


@pytest.mark.parametrize(("source", "spoken"), [
    ("Battery at 85%.", "Battery at eighty five percent."),
    ("Price up 12.5% in 2026", "Price up twelve point five percent in two thousand twenty six"),
    ("Meet at 9:05", "Meet at nine oh five"),
])
def test_english_numbers(source, spoken):
    assert ava.numbers(source) == spoken


def test_mixed_text_keeps_persian_numbers():
    assert "هشتاد و پنج درصد" in ava.numbers("فایل PDF به 85% رسید")


def test_long_number():
    assert ava.numbers("۳" * 5000).split() == ["سه"] * 5000


@pytest.mark.parametrize("sample", ["می‌روم و برمی‌گردم. ", "سلام", "Hello", "العربية", "你好", "ภาษาไทย", "tiếng Việt"])
def test_lossless_job(tmp_path, sample):
    text = sample * 150 + " 12.5%"
    job = tts_job.open_job("tinyava", text, {"voice": "mana"}, 1., tmp_path)
    assert len(job.pieces) > 1
    assert all(len(p.strip()) <= 95 for p in job.pieces)
    assert "".join(job.pieces) == ava.numbers(text)
    assert tts_plan.estimate(text, "tinyava", "cpu").units == tts_plan.speech_units(ava.numbers(text))


@pytest.mark.parametrize("data", [b"good", b"evil", b"goo", b"good!"])
def test_install(monkeypatch, tmp_path, data):
    import requests
    from core import offline

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            yield data

    monkeypatch.setattr(ava, "model_dir", lambda: tmp_path / "مدل")
    monkeypatch.setattr(ava, "FILES", {"test": ("https://example.org", 4, hashlib.sha256(b"good").hexdigest())})
    monkeypatch.setattr(offline, "require_online", lambda *args: None)
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: Reply())
    if data != b"good":
        with pytest.raises(ValueError):
            ava.download()
        assert not ava.is_downloaded()
        assert not (ava.model_dir() / "test").exists()
    else:
        path = ava.download() / "test"
        assert ava.is_downloaded()
        path.write_bytes(b"evil")
        assert not ava.is_downloaded()
        ava.download()
        assert path.read_bytes() == data


def test_resume_join(tmp_path):
    def speak(text, path, progress):
        with wave.open(path, "wb") as out:
            out.setparams((1, 2, 24000, 0, "NONE", ""))
            out.writeframes(b"\x01\x00" * 100)
        stop.set()
        return .1

    stop = threading.Event()
    args = ("tinyava", "سلام دنیا. " * 30, {"voice": "mana"}, 1., tmp_path)
    with pytest.raises(tts_job.Cancelled):
        tts_job.run(tts_job.open_job(*args), speak, cancel_event=stop)
    job = tts_job.open_job(*args)
    assert len(job.done) == 1
    result = tts_job.run(job, speak)
    with wave.open(result.output_path, "rb") as f:
        assert f.getnframes() == 100 * len(job.pieces) + 2400 * (len(job.pieces) - 1)
    assert synthetic_audio.read_info(result.output_path)["ICMT"] == synthetic_audio.AI_COMMENT


def test_adjacent_scripts():
    assert ava.spans("سلامMayaخوبی") == [("fa", "سلام"), ("en", "Maya"), ("fa", "خوبی")]
    assert ava.spans("خوبی می‌روم") == [("fa", "خوبی می‌روم")]


def test_retry_cap_and_tag(monkeypatch, tmp_path):
    import numpy as np
    calls = []

    class Fake:
        def synthesize(self, text, voice, speed):
            if len(text) > 4:
                raise ava._TooLong
            calls.append((text, voice.sid))
            return np.ones(60, np.float32) * .5

    monkeypatch.setattr(ava, "_load", lambda path: Fake())
    monkeypatch.setattr(ava, "model_dir", lambda: tmp_path)
    path = tmp_path / "گفتار.wav"
    ava.generate("سلامسلام", "parisa", str(path))
    assert calls == [("سلام", 0)] * 2
    assert synthetic_audio.read_info(path)["ICMT"] == synthetic_audio.AI_COMMENT
    with pytest.raises(ValueError):
        ava.generate("سلام" * 30, "mana", str(path))
    with pytest.raises(ValueError):
        ava.generate("hello", "maya", str(path), speed=2.)
    stop = threading.Event()
    stop.set()
    with pytest.raises(RuntimeError, match="Cancelled"):
        ava.generate("Hello", "maya", str(path), cancel_event=stop)


def test_inference_limits():
    import numpy as np

    class Session:
        frames = 30
        token = 0

        def run(self, names, inputs):
            if names == ["audio"]:
                return [np.ones((1, self.frames * 256), np.float32)]
            return [np.array([[[1 - self.token, self.token]]])]

    model = object.__new__(ava.Engine)
    sess = Session()
    model.enc = model.dec = model.tts = sess
    with pytest.raises(ava._TooLong):
        model.g2p("سلام")
    sess.token = 1
    assert model.g2p("سلام") == ""
    model.lex = {}
    args = ava.VOICES[0], 1.
    assert model.synthesize("hello", *args).size == 30 * 256
    with pytest.raises(ava._TooLong):
        model.synthesize("س" * 128, *args)
    sess.frames = 3000
    with pytest.raises(ava._TooLong):
        model.synthesize("hello", *args)
    sess.frames = 0
    with pytest.raises(ValueError):
        model.synthesize("hello", *args)
    model.phonemize = lambda _: ([1] * 512, [0] * 512)
    with pytest.raises(ava._TooLong):
        model.synthesize("hello", *args)


def test_offline_lock_and_cancel(tmp_path, monkeypatch):
    import contextlib
    import requests
    from core import offline, optional_deps

    monkeypatch.setattr(ava, "model_dir", lambda: tmp_path / "hub")
    monkeypatch.setattr(requests, "get", lambda *a, **kw: pytest.fail("Unexpected network access"))
    monkeypatch.setattr(offline, "is_offline", lambda *a: True)
    with pytest.raises(offline.OfflineModeError):
        ava.download()
    assert not ava.model_dir().exists()
    monkeypatch.setattr(offline, "is_offline", lambda *a: False)
    monkeypatch.setattr(optional_deps, "_extras_file_lock", lambda *a, **kw: contextlib.nullcontext(False))
    with pytest.raises(RuntimeError, match="lock"):
        ava.download()
    event = threading.Event()
    event.set()
    with pytest.raises(RuntimeError, match="Cancelled"):
        ava.download(cancel_event=event)


def test_no_silent_span_loss():
    model = object.__new__(ava.Engine)
    model.lex = {}
    model.g2p = lambda s: ""
    with pytest.raises(ValueError):
        model.phonemize("Hello سلام")
    assert model.phonemize("Hello!")


def test_revision_separates_jobs(monkeypatch):
    args = ("tinyava", "سلام", {"voice": "mana"}, 1.)
    first = tts_job.job_key(*args)
    assert tts_job.job_key(*args) == first
    monkeypatch.setattr(ava, "VERSION", "different")
    assert tts_job.job_key(*args) != first


@pytest.mark.parametrize(("source", "expected"), [
    ("Pay $.50", "Pay zero point five zero dollars"),
    ("Rate -.5 to −.5", "Rate minus zero point five to minus zero point five"),
    ("Rate .5-.8", "Rate zero point five-zero point eight"),
    ("Rate 1–.5", "Rate one–zero point five"),
    ("نرخ ٫۵٪ می‌شود", "نرخ صفر ممیز پنج درصد می‌شود"),
    ("Pay 1.000,5", "Pay one thousand point five"),
    ("Pay 1,000.5", "Pay one thousand point five"),
    ("At 10:05", "At ten oh five"),
    ("Walk 1/2 mile", "Walk one over two mile"),
    ("سهم ۱/۲", "سهم یک روی دو"),
    ("Total 3.5M", "Total three point five million"),
    ("v1.2.3 x.5.mp3 ...5", "v one point two.three x.five.mp three ...five"),
    ("File .5.wav", "File .five.wav"),
])
def test_spoken_amounts(source, expected):
    assert ava.numbers(source) == expected


def test_decimal_like_file_extensions_keep_their_original_reading():
    assert ava.numbers("Open .7z or .3gp") == "Open .seven z or .three gp"
    assert ava.numbers("Play clip3.5M.mp3") == "Play clip three point five M.mp three"


@pytest.mark.parametrize("price", ["€12,50", "12,50 €", "$0,99", "£ 1,2", "₹-1000,05",
                                   "1234,5¥", "€1.012,50", "€۱۲,۵۰", "۱۲,۳ ﷼"])
def test_currency_decimal_comma(price):
    for context in ("Price ", "می‌شود "):
        assert ava.numbers(context + price) == ava.numbers(context + price.replace(".", "").replace(",", "."))


def test_currency_grouping_and_lists():
    for price in ("$1,234.50", "£1,234,567", "1,234 €", "€12,345"):
        assert ava.numbers("Price " + price) == ava.numbers("Price " + price.replace(",", ""))
    assert ava.numbers("List 12,50") == "List twelve,fifty"


def test_currency_spacing_and_job_identity(monkeypatch):
    assert ava.numbers("Pay 12,50\xa0€") == ava.numbers("Pay €12.50")
    assert ava.numbers("Pay €\u202f12,50") == ava.numbers("Pay €12.50")
    def key(text):
        return tts_job.job_key("tinyava", text, {}, 1.)
    new, same = key("Pay €12,50"), key("Pay €1,250")
    monkeypatch.setattr(ava, "price_version", lambda text: ava.VERSION)
    assert new != key("Pay €12,50") and same == key("Pay €1,250")
