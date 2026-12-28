"""The page plays the chosen stream without any external file or script."""
from __future__ import annotations

import array
import base64
import re
import shutil
import subprocess
import threading
from contextlib import contextmanager

import pytest

from core import burn_subs, convert
from core._proc import new_session_kwargs
from core.paths import bundled_binary
from core.writers import html_transcript as ht


def ffmpeg(*args):
    if not shutil.which(bundled_binary("ffmpeg")):
        pytest.skip("needs FFmpeg")
    return subprocess.run([bundled_binary("ffmpeg"), "-v", "error", *args], check=True,
                          capture_output=True, stdin=subprocess.DEVNULL, **new_session_kwargs()).stdout


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    path = tmp_path_factory.mktemp("گفتگو") / "private.mka"
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=16000:d=60",
           "-f", "lavfi", "-i", "sine=frequency=900:duration=60",
           "-map", "0:a", "-map", "1:a", "-metadata", "title=PrivateTitle",
           "-metadata:s:a:1", "artist=PrivateArtist", "-c:a", "pcm_s16le", str(path))
    return path


ROWS = [{"start": 0, "end": 60, "text": 'می‌خواهم این داستان را بخوانم و برای شما تعریف کنم '
         '</audio><script>bad()</script>', "audio_track": 1}]


def test_cancel_text_only_fallback_after_staging(tmp_path):
    target = tmp_path / "fallback.html"
    with pytest.raises(burn_subs.BurnCancelled):
        ht.write_page(ROWS, "", out_path=str(target), audio="none", create_only=True,
                      cancel_check=lambda: True)
    assert not list(tmp_path.iterdir())
    ht.write_page(ROWS, "", out_path=str(target), audio="none", create_only=True,
                  cancel_check=lambda: False)
    assert target.is_file()
    confirmed = target.lstat()
    with pytest.raises(burn_subs.BurnCancelled):
        ht.write_page(ROWS, "", out_path=str(target), audio="none", confirmed=confirmed,
                      cancel_check=ht._replace_lock.locked)
    assert ht.os.path.samestat(confirmed, target.lstat())


def test_embedded_page_contains_only_the_selected_audio(source, tmp_path):
    out = tmp_path / "影片.html"
    progress = []
    ht.write_page(ROWS, str(source), out_path=str(out), audio="embedded", title="Title",
                  progress_cb=progress.append)
    assert list(tmp_path.iterdir()) == [out]
    page = out.read_text("utf-8")
    assert "media-src data: blob:;" in page and "file:" not in page
    assert 'dir="rtl"' in page and "<script>bad()" not in page and "private.mka" not in page
    assert "<noscript>" in page and "<audio " in page and 'data-track="1"' not in page
    match = re.search('<audio [^>]*controls [^>]*src="data:audio/mpeg;base64,([^"]+)"', page)
    assert match
    sound = base64.b64decode(match[1], validate=True)
    assert b"Private" not in sound and abs(len(sound) - 240000) < 1000
    mp3 = tmp_path / "copy.mp3"
    mp3.write_bytes(sound)
    pcm = ffmpeg("-i", str(mp3), "-ac", "1", "-ar", "8000", "-f", "s16le", "-")
    assert max(array.array("h", pcm)) > 1000
    assert progress[-1] == 100 and sorted(progress) == progress
    linked = ht.build_page(ROWS, audio_href="movie.mka")
    assert "media-src 'self' file:;" in linked and "media-src data:" not in linked


@pytest.mark.parametrize("mode", ["linked", "embedded", "none"])
@pytest.mark.parametrize("change", ["unchanged", "edited", "appeared", "during"])
def test_chooser_replaces_only_the_confirmed_page(source, tmp_path, monkeypatch, mode, change):
    from app.dialogs import share_page as sp

    out, errors = tmp_path / "سلام.html", []
    if change != "appeared":
        out.write_bytes(b"old")
    monkeypatch.setattr(sp, "ask_options", lambda *a, **k: ("save", False, mode != "linked"))
    monkeypatch.setattr(sp.filedialog, "asksaveasfilename", lambda **k: str(out))
    monkeypatch.setattr(sp.messagebox, "showerror", lambda *a, **k: errors.append(a))
    monkeypatch.setattr(sp, "notify", lambda *a: None)
    monkeypatch.setattr(sp, "_save_with_sound", lambda master, save: save(audio=mode))
    module, name = (convert, "_stage_output_chunks") if change == "during" else (ht, "write_page")
    original = getattr(module, name)

    def collide(*args, **kwargs):
        if change != "unchanged":
            out.write_bytes(b"another editor")
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, collide)
    result = sp.save_shareable_page(None, segments=ROWS, media_path=str(source), json_path=str(tmp_path / "t.json"))
    assert list(tmp_path.iterdir()) == [out]
    if change == "unchanged":
        assert result == str(out) and not errors
        page = out.read_text("utf-8")
        assert ("<audio " in page) == (mode != "none")
        assert ('src="data:audio/mpeg;base64,' in page) == (mode == "embedded")
    else:
        assert result is None and errors and out.read_bytes() == b"another editor"


def test_two_saves_confirming_the_same_version_cannot_both_replace_it(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import suppress

    out = tmp_path / "page.html"
    out.write_bytes(b"old")
    confirmed, replace = out.lstat(), ht.os.replace
    race = threading.Barrier(2)

    def publish(*args):
        with suppress(threading.BrokenBarrierError):
            race.wait(timeout=1)
        replace(*args)

    monkeypatch.setattr(ht.os, "replace", publish)
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(ht.write_page, ROWS, "", out_path=str(out), confirmed=confirmed) for _ in range(2)]
    assert {type(j.exception()) for j in jobs} == {type(None), FileExistsError}


@pytest.mark.parametrize("stage", ["cancel", "flush", "race", "taken"])
def test_embedded_save_is_exclusive_and_cancellable(source, tmp_path, monkeypatch, stage):
    out = tmp_path / "page.html"
    cancel = threading.Event()
    original = convert._stage_output_chunks

    def stage_page(*args):
        staged = original(*args)
        if stage == "flush":
            cancel.set()
        elif stage == "race":
            out.write_bytes(b"other")
        return staged

    monkeypatch.setattr(convert, "_stage_output_chunks", stage_page)
    if stage == "taken":
        out.write_bytes(b"other")
    collision = stage in ("race", "taken")
    with pytest.raises(FileExistsError if collision else burn_subs.BurnCancelled):
        ht.write_page(ROWS, str(source), out_path=str(out), audio="embedded",
                      progress_cb=lambda p: cancel.set() if p >= 50 and stage == "cancel" else None,
                      cancel_check=cancel.is_set)
    assert list(tmp_path.iterdir()) == ([out] if collision else [])
    if collision:
        assert out.read_bytes() == b"other"
    assert not burn_subs.has_active_burns()


def test_missing_or_conflicting_track_never_embeds_default(source, tmp_path):
    for extra in ({"audio_track": 0}, {"audio_track": -1}, {"audio_track": True}):
        with pytest.raises(ValueError):
            ht.write_page([*ROWS, extra], str(source), out_path=str(tmp_path / "page.html"), audio="embedded")
    with pytest.raises(RuntimeError):
        ht.write_page([dict(ROWS[0], audio_track=4)], str(source), out_path=str(tmp_path / "page.html"),
                      audio="embedded")
    assert not list(tmp_path.iterdir())


def test_real_limit_even_when_transcript_ends_early(source, tmp_path, monkeypatch):
    from core import page_audio

    monkeypatch.setattr(page_audio, "MAX_BYTES", 200000)
    with pytest.raises(ValueError):
        ht.write_page([dict(ROWS[0], end=1)], str(source), out_path=str(tmp_path / "page.html"),
                      audio="embedded")
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("offset,gap", [(0, False), (2, False), (0, True)])
def test_selected_audio_follows_speech_clock(tmp_path, offset, gap):
    source = tmp_path / "two.mka"
    # Express the hole in packet timestamps. Some ffmpeg versions retain
    # all three seconds of the sine wave with an aselect filter.
    duration = 2 if gap else 3
    ffmpeg("-f", "lavfi", "-i", "anullsrc=r=16000:d=6",
           "-itsoffset", str(offset), "-f", "lavfi", "-i", f"sine=frequency=900:duration={duration}",
           "-map", "0:a", "-map", "1:a", "-filter:a:1",
           "asetpts='PTS+gte(T,1)/TB'" if gap else "anull", "-c:a", "pcm_s16le", str(source))
    raw = ffmpeg("-i", str(source), "-map", "0:a:1", "-ar", "8000", "-f", "s16le", "-")
    assert abs(len(raw) / 16000 - duration) < .05
    out = tmp_path / "out.html"
    ht.write_page([dict(ROWS[0], start=offset + 2.5, end=offset + 3)], str(source),
                  out_path=str(out), audio="embedded")
    mp3 = tmp_path / "copy.mp3"
    mp3.write_bytes(base64.b64decode(re.search('src="data:audio/mpeg;base64,([^"]+)"',
                                              out.read_text("utf-8"))[1]))
    pcm = array.array("h", ffmpeg("-i", str(mp3), "-ar", "8000", "-f", "s16le", "-"))
    assert abs(len(pcm) / 8000 - (offset + 3)) < .05
    if offset:
        assert max(pcm[:offset * 8000 - 400]) < 100
    assert max(pcm[(offset + 2) * 8000 + 400:]) > 1000
    if gap:
        assert max(pcm[10000:14000]) < 100


def test_unknown_repair_track_never_embeds_first_stream(source, tmp_path):
    out = tmp_path / "out.html"
    with pytest.raises(ValueError):
        ht.write_page([dict(ROWS[0], audio_track=None, audio_repaired=True)], str(source),
                      out_path=str(out), audio="embedded")
    assert not out.exists()


def test_repaired_audio_is_streamed_intact_and_treats_ordinal_as_original(monkeypatch, tmp_path):
    from core import _checkpoint, clip_export

    media = tmp_path / "repaired-audio-1-abcdefgh.wav"
    media.write_bytes(b"raw")
    monkeypatch.setattr(_checkpoint, "partials_dir", lambda: tmp_path)
    expected = bytes(range(256)) * 1700 + b"end!"
    encoded = tmp_path / "test.mp3"
    encoded.write_bytes(expected)

    @contextmanager
    def encode(source, folder, ext, track, length, command, *args, decode_selected):
        assert not decode_selected
        assert track == 0
        assert "0:a:0" in command(source, str(encoded))
        yield str(encoded), lambda: None

    monkeypatch.setattr(clip_export, "staged_encoding", encode)
    out = tmp_path / "view.html"
    ht.write_page([dict(ROWS[0], audio_repaired=True)], str(media),
                  title='src="data:audio/mpeg;base64,"', out_path=str(out), audio="embedded")
    content = out.read_text("utf-8")
    match = re.search('<audio [^>]*src="data:audio/mpeg;base64,([^"]+)"', content)
    assert match and base64.b64decode(match[1], validate=True) == expected
    assert media.read_bytes() == b"raw"
