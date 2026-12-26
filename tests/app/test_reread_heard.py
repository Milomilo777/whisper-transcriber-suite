"""Comparison playback, including temporary decoded copies, follows the recording that was read."""
import os
from pathlib import Path
import shutil
import subprocess
import time
from threading import Event, current_thread, main_thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import viewer_reread as rr, viewer_sound as sound
from core import reread


@pytest.mark.parametrize("extension", ["mkv", "wav"])
@pytest.mark.parametrize("change", ["same", "before", "during", "after", "replay", "preparing"])
def test_comparison_hears_the_take_being_applied(tmp_path, monkeypatch, extension, change):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg required for PCM samples")
    np = pytest.importorskip("numpy")
    path = tmp_path / f"درس‌ یک.{extension}"
    export = tmp_path / f"第二.{extension}"
    for output, hz in ((path, 300), (export, 1250)):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        f"sine=frequency={hz}:duration=1:sample_rate=16000", "-c:a", "pcm_s16le", str(output)],
                       check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def samples(file):
        return reread.audio_slice(str(file), 0, 0, 1, False)

    original, replacement = samples(path), samples(export)
    assert not np.array_equal(original, replacement)
    heard = []

    def player():
        child = Mock(closed=Event(), state="Stopped")
        child.closed.set()
        child.is_playing.return_value = False
        child.get_time.return_value = 0
        child.play.side_effect = lambda: heard.append(samples(child.open.call_args.args[0]))
        return child

    monkeypatch.setattr(sound, "SoundPlayer", player)
    monkeypatch.setattr(sound, "scratch_dir", lambda: tmp_path)
    lines = [dict(start=0, end=1, text="old", speaker="می‌نا")]
    win = rr.Compare.__new__(rr.Compare)
    win.viewer = SimpleNamespace(master=SimpleNamespace(), segments=lines, _ear=None, _sound=None,
                                 media_path=str(path), vlc_player=None, _apply_edit=Mock())
    win.source, win.track, win.sound = str(path), 0, None
    win.listen_timer = win.recording = None
    win.preview = []
    win.part = reread.Selection(lines, [0])
    win.after = win.after_cancel = win.status = win.destroy = win.use = win.fill = win.new = Mock()
    win.model = win.language = Mock()
    win.model.current.return_value = 0
    win.models = [rr.Choice("tiny", "Tiny", {"model_path": "test"}, True)]
    win.languages = ["fa"]
    win.settings = rr.Defaults(0, "fa", {})
    win.cancel = Event()
    monkeypatch.setattr(rr, "_slot", Mock())
    rr._slot.locked.return_value = False
    monkeypatch.setattr(reread, "fits", lambda slug: True)
    monkeypatch.setattr(rr.live_model, "is_downloaded", lambda cfg: True)
    seen = []

    def read(request, cancel):
        seen.append(samples(request["path"]))
        return [(.1, .9, "آزمون")]

    def background(work, done, **kwargs):
        if change == "during" and kwargs.get("job"):
            play()
            os.replace(export, path)
        done(work())

    monkeypatch.setattr(reread, "run", read)
    win.background = background

    def play():
        count = len(heard)
        win.play()
        deadline = time.monotonic() + 15
        while win.sound and len(heard) == count:
            assert time.monotonic() < deadline
            time.sleep(.01)
            win.listen()

    try:
        play()
        assert (Path(win.sound.route[0]) == path) == (extension == "wav")
        assert np.array_equal(heard[0], original)
        if change == "before":
            os.replace(export, path)
        win.read()
        assert win.preview[0].text == "آزمون"
        if change == "after":
            os.replace(export, path)
        if change == "preparing":
            prepare = sound.prepare

            def replace(*args):
                route = prepare(*args)
                os.replace(export, path)
                return route

            monkeypatch.setattr(sound, "prepare", replace)
        identity = rr._recording

        def checked(source):
            assert current_thread() is not main_thread()
            return identity(source)

        with monkeypatch.context() as checks:
            checks.setattr(rr, "_recording", checked)
            play()
            if change == "replay":
                os.replace(export, path)
                play()
        if change in ("after", "replay", "preparing"):
            assert win.sound is None and not win.preview
            assert len(heard) == (2 if change == "replay" else 1)
            win.viewer._apply_edit.assert_not_called()
        else:
            assert len(heard) == (3 if change == "during" else 2) and np.array_equal(heard[-1], seen[0])
            assert np.array_equal(seen[0], original if change == "same" else replacement)
            win.apply()
            assert win.viewer._apply_edit.call_args.args[0][0]["text"] == "آزمون"
    finally:
        if win.sound:
            win.sound.close()


@pytest.mark.parametrize("failure", ["opening", "replay", "paused", "stopped", "unchanged"])
def test_replay_cannot_bypass_a_failed_or_cancelled_source_check(monkeypatch, failure):
    child = Mock(state="Stopped")
    child.is_playing.return_value = False
    monkeypatch.setattr(sound, "SoundPlayer", lambda: child)
    monkeypatch.setattr(sound, "prepare", lambda *_: ("same.wav", 0, 1000))
    attempts = []
    waiting, finish, returned = Event(), Event(), Event()

    def verify():
        attempts.append(current_thread())
        if len(attempts) == 2 and failure == "opening":
            raise OSError("source unavailable")
        if len(attempts) >= 3:
            waiting.set()
            finish.wait(5)
            returned.set()
            if failure == "replay":
                raise OSError("source unavailable")
        return True

    player = sound.Playback()
    try:
        player.open("same.wav", 0, 0, verify=verify)
        player.play()
        assert player.ready.wait(10)
        player.poll()
        if failure == "opening":
            assert player.state == "Error"
            child.open.assert_not_called()
            return
        child.play.assert_called_once()
        player.play()
        assert waiting.wait(10)
        assert player.is_playing()
        if failure in ("paused", "stopped"):
            if failure == "paused":
                player.pause()
            else:
                player.stop()
            assert not player.is_playing()
        finish.set()
        assert returned.wait(10)
        attempts[-1].join(10)
        player.poll()
        assert child.play.call_count == (2 if failure == "unchanged" else 1)
        assert (player.state == "Error") == (failure == "replay")
        assert not player.is_playing()
    finally:
        finish.set()
        player.close()
