"""Small local media checks with the release tools on PATH. No ASR or GUI."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import threading
from types import SimpleNamespace

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service, subbed_video
from core import _threads, burn_subs, media_audio, transcriber


def _binary(name):
    path = shutil.which(name)
    if not path:
        pytest.skip(f"Put {name} on PATH to run the local media checks")
    return path


def _encode(*args):
    subprocess.run(
        [_binary("ffmpeg"), "-nostdin", "-v", "error", *args],
        check=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def test_burn_keeps_the_soundtrack_selected_for_transcription(tmp_path, monkeypatch):
    _binary("ffprobe")
    for module in (burn_subs, media_audio):
        monkeypatch.setattr(module, "bundled_binary", _binary)
    monkeypatch.setattr(burn_subs, "_journal_dir", lambda: str(tmp_path / "journal"))
    monkeypatch.setattr(burn_subs, "_produced", set())
    monkeypatch.setattr(burn_subs, "_reserved", {})
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kw: target())
    monkeypatch.setattr(subbed_video.desktop_alert, "burn_done", lambda *_: None)
    monkeypatch.setattr(subbed_video.desktop_alert, "chain_failed", lambda *_: None)
    media = str(tmp_path / "Talk.mkv")
    _encode(
        "-f", "lavfi", "-i", "color=size=160x90:rate=10:duration=2",
        "-f", "lavfi", "-i", "sine=f=440:d=2", "-f", "lavfi", "-i", "sine=f=880:d=2",
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-threads", "1",
        "-c:v", "libx264", "-c:a", "aac", "-ac:a:0", "1", "-ac:a:1", "2",
        "-disposition:a:0", "0", "-disposition:a:1", "0",
        "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", media,
    )
    srt = tmp_path / "Talk.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    tr = SimpleNamespace(file_path=media, audio_track=None, output_paths=[str(srt)])
    transcriber._choose_default_track(tr)
    inputs = media_audio.probe_audio_tracks(media)
    assert len(inputs) == 2 and tr.audio_track is not None
    dl = VideoDownloadTask("https://example.org/talk", str(tmp_path), "Video", {},
                           make_subbed_video=True)
    dl.saved_path = media
    dl.transcription_task = tr
    app = SimpleNamespace(
        log=lambda *_: None, refresh_download_queue=lambda: None, post_to_main=lambda fn: fn(),
    )

    subbed_video.after_transcription(app, dl, tr, finished=True)

    assert dl.status == "finished" and dl.burned_path
    actual = media_audio.probe_audio_tracks(dl.burned_path)
    assert [track.language for track in actual] == [inputs[tr.audio_track].language]


def test_later_playlist_404_keeps_finished_mp3(tmp_path, monkeypatch):
    binary = _binary("yt-dlp")
    ffmpeg = Path(_binary("ffmpeg"))
    _binary("ffprobe")
    source, out = tmp_path / "src", tmp_path / "out"
    source.mkdir()
    out.mkdir()
    _encode("-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "aac", str(source / "one.m4a"))
    (source / "list.html").write_text(
        '<html><head><title>Lecture</title></head><body>'
        '<audio controls src="one.m4a"></audio><audio controls src="missing.m4a"></audio>'
        '</body></html>', encoding="utf-8",
    )
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(download_service, "_claims_path", lambda: tmp_path / "claims.json")
    app = SimpleNamespace(
        entry_file=__file__, download_events=Queue(), app_config={},
    )
    service = download_service.DownloadService(app)
    handler = partial(SimpleHTTPRequestHandler, directory=str(source))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/list.html"
            task = VideoDownloadTask(url, str(out), "Audio", {"mode": "Audio", "output": "mp3"})
            command = download_service.build_download_command(
                task, yt_dlp_path=binary, bin_path=str(ffmpeg.parent),
            )
            command[1:1] = ["--ignore-config", "--no-cache-dir", "--retries", "0"]
            rc, error, *_ = service._run_media_process(task, command)
        finally:
            server.shutdown()
            thread.join(timeout=5)

    logs = [msg for kind, _, msg in app.download_events.queue if kind == "log"]
    assert rc and "404" in error and any("[ExtractAudio]" in line for line in logs), logs
    assert any(p.stat().st_size > 0 for p in out.glob("*.mp3")), logs


def test_separate_audio_replaces_the_embedded_track_in_the_saved_file(tmp_path, monkeypatch):
    binary = _binary("yt-dlp")
    ffmpeg = Path(_binary("ffmpeg"))
    _binary("ffprobe")
    monkeypatch.setattr(media_audio, "bundled_binary", _binary)
    monkeypatch.setenv("NO_PROXY", "*")
    source, out = tmp_path / "src", tmp_path / "out"
    source.mkdir()
    out.mkdir()
    _encode("-f", "lavfi", "-i", "color=size=160x90:rate=10:duration=2",
            "-f", "lavfi", "-i", "sine=f=440:d=2", "-threads", "1", "-c:v", "libx264",
            "-c:a", "aac", "-ac", "2", str(source / "video.mp4"))
    _encode("-f", "lavfi", "-i", "sine=f=880:d=2", "-c:a", "aac", "-ac", "1",
            str(source / "chosen.m4a"))
    handler = partial(SimpleHTTPRequestHandler, directory=str(source))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        metadata = tmp_path / "talk.info.json"
        metadata.write_text(json.dumps({
            "id": "talk", "title": "Talk", "extractor": "generic", "extractor_key": "Generic",
            "formats": [
                dict(format_id="18", url=url + "/video.mp4", ext="mp4", height=90,
                     acodec="mp4a.40.2", vcodec="avc1"),
                dict(format_id="140", url=url + "/chosen.m4a", ext="m4a",
                     acodec="mp4a.40.2", vcodec="none"),
            ],
        }), encoding="utf-8")
        task = VideoDownloadTask(url, str(out), "Video", {
            "mode": "Audio and video", "output": "mp4",
            "video": {"kind": "format_id", "format_id": "18", "has_audio": True},
            "audio": {"kind": "format_id", "format_id": "140"},
        })
        command = download_service.build_download_command(
            task, yt_dlp_path=binary, bin_path=str(ffmpeg.parent),
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [binary, "--ignore-config", "--no-cache-dir", "--load-info-json",
                 str(metadata), *command[1:command.index("--")]],
                capture_output=True, text=True, encoding="utf-8", timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert result.returncode == 0, result.stderr
    tracks = media_audio.probe_audio_tracks(str(out / "Talk.mp4"))
    assert [track.channels for track in tracks] == [1]
