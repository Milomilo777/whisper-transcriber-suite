"""The built-in player must never guess a position while a copy is being made."""
import threading
import time
import wave
from unittest.mock import Mock

from app.dialogs import viewer_sound as sound


def recording(path):
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        f.writeframes(bytes(32000))


def test_direct_pcm_and_store_check(tmp_path, monkeypatch):
    path = tmp_path / "گفت‌وگو.wav"
    recording(path)
    assert sound.prepare(str(path), 0, threading.Event()) == (str(path), 0, 1000)
    monkeypatch.setattr(sound.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert not sound.store_available()
    dll = tmp_path / "_sounddevice_data/portaudio-binaries/libportaudio64bit.dll"
    dll.parent.mkdir(parents=True)
    dll.touch()
    assert sound.store_available()


def test_latest_click_waits_for_full_decoded_track(tmp_path, monkeypatch):
    gate = threading.Event()
    copy = tmp_path / "copy.wav"
    child = Mock()
    monkeypatch.setattr(sound, "SoundPlayer", lambda: child)

    def decode(source, ordinal, folder, cancelled, *, stereo):
        assert stereo
        assert ordinal == 2
        gate.wait(4)
        recording(copy)
        return copy

    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", decode)
    player = sound.Playback()
    player.open(str(tmp_path / "joined.ts"), 2, 5)
    player.play()
    player.seek(700)
    player.poll()
    child.play.assert_not_called()
    gate.set()
    for _ in range(200):
        player.poll()
        if child.play.called:
            break
        time.sleep(.01)
    child.open.assert_called_once_with(str(copy), 0, 700)
    child.play.assert_called_once()
    player.close()
    child.close.assert_called_once()
    for _ in range(200):
        if not copy.exists():
            break
        time.sleep(.01)
    assert not copy.exists()


def test_truncated_wave_never_uses_direct_seek(tmp_path, monkeypatch):
    path = tmp_path / "damaged.wav"
    recording(path)
    path.write_bytes(path.read_bytes()[:512])
    copy = tmp_path / "decoded.wav"
    recording(copy)
    monkeypatch.setattr(sound.media_audio, "prepare_audio_track", lambda *args, **kwargs: copy)
    assert sound.prepare(str(path), 0, threading.Event())[0] == str(copy)


def test_store_click_pause_and_destroy(tmp_path, monkeypatch):
    import json
    import tkinter as tk
    from app.dialogs import transcript_viewer as tv

    path = tmp_path / "談話.wav"
    recording(path)
    transcript = path.with_suffix(".json")
    transcript.write_text(json.dumps([{"text": "line", "start": .25, "end": .6}]))
    child = Mock(state="Playing", error="")
    child.is_playing.return_value = False
    child.get_time.return_value = 250
    monkeypatch.setattr(sound, "SoundPlayer", lambda: child)
    monkeypatch.setattr(tv.distribution, "is_store_build", lambda: True)
    monkeypatch.setattr(sound, "store_available", lambda: True)
    monkeypatch.setattr(tv, "_try_load_vlc", Mock(side_effect=AssertionError))
    root = tk.Tk()
    try:
        viewer = tv.TranscriptViewer(root, str(transcript))
        assert viewer._sound.ready.wait(3)
        viewer._seek_to(.25)
        viewer._toggle_play()
        viewer._sound.poll()
        child.play.assert_called_once()
        # Preparation may complete on the first tick or after the click.
        if child.open.call_args.args[-1] != 250:
            child.seek.assert_called_with(250)
        child.is_playing.return_value = True
        monkeypatch.setattr(tv.distribution, "is_store_build", lambda: False)
        viewer._find_vlc_again()
        viewer._toggle_play()
        child.pause.assert_called_once()
    finally:
        root.destroy()
    child.close.assert_called_once()


def test_picture_probe_uses_streams_not_suffix(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext

    import av

    recording(tmp_path / "音声.mp4")
    assert sound.audio_only(str(tmp_path / "音声.mp4"))
    assert not sound.audio_only(str(tmp_path / "missing.mp3"))
    streams = SimpleNamespace(audio=[True], video=[SimpleNamespace(disposition=1024)])
    monkeypatch.setattr(av, "open", lambda *a, **kw: nullcontext(SimpleNamespace(streams=streams)))
    assert sound.audio_only("album.mp3")
    streams.video.append(SimpleNamespace(disposition=1))
    assert not sound.audio_only("movie.mp4")


def test_zero_change_time_removes_only_unchanged_decode(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(sound, "_change_time", lambda *_: 0)
    path = tmp_path / "می‌روم.wav"
    recording(path)
    cleanup = sound._copy_cleanup(path)
    stamp = path.stat()
    path.write_bytes(b"x" * stamp.st_size)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    cleanup()
    assert path.exists()
    sound._copy_cleanup(path)()
    assert not path.exists()


def test_missing_digest_cannot_retire_a_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(sound, "_change_time", lambda *_: 0)
    monkeypatch.setattr("app.dialogs.viewer_exports.file_stamp", lambda *_: None)
    path = tmp_path / "decode.wav"
    recording(path)
    sound._copy_cleanup(path)()
    assert path.exists()


def test_linux_video_hint(monkeypatch):
    from app.dialogs import transcript_viewer as viewer

    monkeypatch.setattr(viewer.sys, "platform", "linux")
    window = Mock(_closing=False, _sound=Mock(state="Playing"), _vlc_note=Mock())
    for path, video in (("می‌روم.MP4", True), ("speech.wav", False)):
        window.media_path = path
        viewer.TranscriptViewer._update_position(window)
        assert ("VLC" in window._vlc_note.configure.call_args.kwargs["text"]) == video
