"""Ready-made selection previews never replace a reading."""
import hashlib
from pathlib import Path
import wave

import pytest

from app.widgets import voice_clone_tab as tab
from core import synthetic_audio, tts_kokoro, tts_tinyava
from tests.app.test_voice_clone_tab import _build, _engine, root, fakes, no_dialogs  # noqa: F401


@pytest.fixture(autouse=True)
def silent(monkeypatch):
    monkeypatch.setattr(tab, "open_async", lambda *args: None)


def test_selected_preview(root, fakes, no_dialogs):
    app = _build(root, fakes)
    _engine(app, tab._engine_labels()["kokoro"], "PRIVATE Ana   Zoe")
    box = app.vc_text
    box.tag_add("sel", "1.8", "1.11")
    app.vc_preview_btn.invoke()  # selection event not processed yet
    assert not fakes["kokoro"]
    root.update()
    assert "selection" in app.vc_preview_btn.cget("text")
    app.vc_preview_btn.invoke()
    assert fakes["kokoro"] == ["Ana"]
    box.tag_remove("sel", "1.0", "end")
    box.tag_add("sel", "1.14", "1.17")
    tab._preview(app)
    box.tag_remove("sel", "1.0", "end")
    tab._preview(app)
    assert fakes["kokoro"] == ["Ana"]
    box.tag_add("sel", "1.11", "1.14")
    root.update()
    tab._preview(app)
    assert fakes["kokoro"][-1] in tab._PREVIEW_TEXT.values()
    app.vc_busy = True
    tab._preview(app)
    app.vc_busy = False
    _engine(app, tab._ENGINE_OMNI, "", tab._MODE_CLONE)
    tab._preview(app)
    assert len(fakes["kokoro"]) == 2 and not fakes["generate"]


@pytest.mark.parametrize("rate,seconds", [(16000, 9), (24000, 9), (22050, 2)])
def test_preview_audio_cap(root, fakes, monkeypatch, tmp_path, no_dialogs, rate, seconds):
    downloads = []
    monkeypatch.setattr(tts_tinyava, "is_downloaded", lambda: bool(downloads))
    monkeypatch.setattr(tts_tinyava, "download", lambda **kw: downloads.append(1))
    app = _build(root, fakes)
    phrase = "می‌روم 👩‍💻 Cafe\u0301"
    _engine(app, tab._ENGINE_TINYAVA, "PRIVATE " + (phrase + " ") * 8 + "a" * 50000)
    box = app.vc_text
    box.tag_add("sel", "1.8", "end-1c")
    root.update()
    draft = box.get("1.0", "end-1c")
    original = tmp_path / "preview.wav"
    original.write_bytes(b"previous")
    app.vc_last_output = str(original)
    app.vc_last_output_sha256 = hashlib.sha256(original.read_bytes()).hexdigest()
    played = []
    hashes = []
    sha = synthetic_audio.sha256_file

    def record(path):
        digest = sha(path)
        hashes.append((path, digest))
        return digest

    monkeypatch.setattr(synthetic_audio, "sha256_file", record)
    app.vc_speed_var.set(1.2)
    get = box.get

    def bounded(first, last):
        value = get(first, last)
        assert "PRIVATE" not in value and len(value) <= 82
        return value

    def generate(text, voice, path, **kwargs):
        assert text.startswith(phrase) and len(text) <= 80
        assert voice == tab._selected_voice(app).key and kwargs["speed"] == 1.2
        with wave.open(path, "wb") as out:
            out.setparams((1, 2, rate, 0, "NONE", ""))
            out.writeframes(b"\x01\x00" * rate * seconds)
        if len(played) == 2:
            kwargs["cancel_event"].set()
        return tts_kokoro.KokoroResult(path, seconds, .1)

    monkeypatch.setattr(box, "get", bounded)
    monkeypatch.setattr(tts_tinyava, "generate", generate)
    monkeypatch.setattr(tab, "open_async", lambda path, *args: played.append(path))
    for _ in range(3):
        app.vc_preview_btn.invoke()
        assert not app.vc_busy
    assert not no_dialogs
    assert get("1.0", "end-1c") == draft
    assert len(played) == len(set(played)) == 2
    for path in played:
        assert Path(path).parent == tmp_path
        assert hashes.count((path, sha(path))) == 2
        with wave.open(path) as src:
            assert src.getframerate() == rate
            assert src.getnframes() == rate * min(8, seconds)
    assert app.vc_last_output == str(original)
    assert app.vc_last_output_sha256 == hashlib.sha256(b"previous").hexdigest()
    assert original.read_bytes() == b"previous" and not fakes["measure"]


def test_delayed_play(root, fakes, monkeypatch):
    from core import _threads
    app = _build(root, fakes)
    _engine(app, tab._engine_labels()["kokoro"], "Ana Zoe")
    played, delayed = [], []
    monkeypatch.setattr(tab, "open_async", lambda path, *args: played.append(path))
    monkeypatch.setattr(_threads, "safe_thread", lambda fn, name:
                        delayed.append(fn) if name == "voice-check-playback" else fn())
    for start, end in [(0, 3), (4, 7)]:
        app.vc_text.tag_remove("sel", "1.0", "end")
        app.vc_text.tag_add("sel", f"1.{start}", f"1.{end}")
        root.update()
        tab._preview(app)
    assert len(delayed) == 2
    delayed[1]()
    assert len(played) == 1
    delayed[0]()
    assert len(played) == 1


def test_multiple_ranges(root, fakes):
    app = _build(root, fakes)
    _engine(app, tab._engine_labels()["kokoro"], "Ana PRIVATE Zoe")
    app.vc_text.tag_add("sel", "1.0", "1.3", "1.12", "1.15")
    tab._preview(app)
    assert not fakes["kokoro"]


@pytest.mark.parametrize("suffix", ["e\u0301", "👩‍💻", "م‌ن", "a" + "\u0301" * 85])
def test_cluster_boundary(root, fakes, suffix):
    app = _build(root, fakes)
    _engine(app, tab._engine_labels()["kokoro"], "a" * 79 + suffix + "end")
    app.vc_text.tag_add("sel", "1.0", "end-1c")
    root.update()
    tab._preview(app)
    assert fakes["kokoro"] == ["a" * 79]


def test_preview_refusals(root, fakes, no_dialogs):
    app = _build(root, fakes)
    _engine(app, tab._engine_labels()["kokoro"], "می‌خواهم Hello")
    for start, end in [("1.0", "1.8"), ("1.9", "end-1c")]:
        app.vc_text.tag_remove("sel", "1.0", "end")
        app.vc_text.tag_add("sel", start, end)
        root.update()
        tab._preview(app)
        assert not fakes["kokoro"] and not app.vc_busy
        assert no_dialogs.pop()
        fakes["free"] = 0
