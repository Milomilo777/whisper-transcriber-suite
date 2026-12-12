"""The Queue's burn action must use the audio and subtitles of the chosen run."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from core import burn_subs


def _burn(tmp_path, monkeypatch, task):
    finished = []
    errors = []
    app = SimpleNamespace(
        log=lambda message: None,
        post_to_main=lambda callback: callback(),
        _burn_subs_done=finished.append,
        _burn_subs_failed=errors.append,
    )
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr("tkinter.messagebox.showwarning", Mock())
    monkeypatch.setattr("tkinter.messagebox.askyesno", lambda *args, **kw: False)
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(tmp_path / "out.mp4"))
    App._burn_subs_for(app, task)
    assert not errors
    return finished


def test_manual_burn_maps_the_audio_track_that_was_transcribed(tmp_path, monkeypatch):
    media = tmp_path / "talk.mp4"
    media.touch()
    srt = media.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nSecond track\n\n", encoding="utf-8")
    task = SimpleNamespace(file_path=str(media), output_paths=[str(srt)], audio_track=1)
    commands = []

    def encode(cmd, **kwargs):
        commands.append(cmd)
        Path(cmd[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(burn_subs, "probe_media", lambda *a, **kw: burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    assert _burn(tmp_path, monkeypatch, task) == [str(tmp_path / "out.mp4")]
    # Without an explicit audio map, ffmpeg can pick the default dub instead.
    cmd = commands[0]
    mapped = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-map"]
    assert "0:a:1" in mapped


@pytest.mark.parametrize(("track", "codecs"), [(0, ["aac"]), (1, ["copy", "aac"])])
def test_burn_uses_selected_codec_and_maps_both_attempts(tmp_path, monkeypatch, track, codecs):
    media = tmp_path / "talk.mp4"
    media.touch()
    srt = media.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nSpeech\n\n", encoding="utf-8")
    streams = [{"codec_type": "video"}, {"codec_type": "audio", "codec_name": "opus"},
               {"codec_type": "subtitle"}, {"codec_type": "audio", "codec_name": "aac"}]
    probe = SimpleNamespace(returncode=0, stdout=json.dumps({"streams": streams}).encode())
    monkeypatch.setattr(burn_subs.subprocess, "run", lambda *a, **kw: probe)
    attempts = []

    def encode(cmd, **kwargs):
        assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-map"] == ["0:V:0", f"0:a:{track}"]
        attempts.append(cmd[cmd.index("-c:a") + 1])
        if attempts[-1] == "copy":
            raise subprocess.CalledProcessError(1, cmd, stderr=b"could not find tag for codec")
        Path(cmd[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    out = tmp_path / "out.mp4"
    burn_subs.burn(str(media), str(srt), str(out), audio_track=track)
    assert attempts == codecs
    with pytest.raises(ValueError, match="missing"):
        burn_subs.burn(str(media), str(srt), str(out), audio_track=2)
    assert out.read_bytes() == b"encoded"


@pytest.mark.parametrize("track", [None, 0])
def test_silent_video_stays_automatic_but_failed_probe_keeps_selection(tmp_path, monkeypatch, track):
    media = tmp_path / "talk.mp4"
    media.touch()
    srt = media.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nSpeech\n\n", encoding="utf-8")
    probe = SimpleNamespace(returncode=int(track is not None), stdout=b'{"streams":[{"codec_type":"video"}]}')
    monkeypatch.setattr(burn_subs.subprocess, "run", lambda *a, **kw: probe)
    maps = []

    def encode(cmd, **kwargs):
        maps.extend(cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-map")
        Path(cmd[-1]).write_bytes(b"encoded")

    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    burn_subs.burn(str(media), str(srt), str(tmp_path / "out.mp4"), audio_track=track)
    assert maps == ([] if track is None else ["0:V:0", "0:a:0"])
