"""The caption pass reserves names, but never creates the media itself."""
import os
from pathlib import Path
from queue import Queue
import sys
from types import SimpleNamespace

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as downloads


def test_intervening_video_is_not_sent_to_transcription(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("FAKE_YTDLP_"):
            monkeypatch.delenv(key)
    monkeypatch.setattr(downloads, "_claims_path", lambda: tmp_path / "claims.json")
    monkeypatch.setattr(downloads, "yt_dlp_js_args", lambda *_: [])
    app = SimpleNamespace(
        app_config={"auto_transcribe_after_download": True}, download_events=Queue(),
        entry_file=__file__, yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "",
        download_current=None, log=lambda *_: None,
    )
    service = downloads.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", lambda: None)
    task = VideoDownloadTask(
        "https://example.org/v/Talk", str(tmp_path), "Audio and video",
        {"mode": "Audio and video", "output": "mp4"}, title="Talk",
        subtitles_enabled=True, subtitle_lang="en",
    )
    command = service.build_download_command(task)
    command[:1] = [sys.executable, str(Path(__file__).with_name("_fake_ytdlp.py"))]
    monkeypatch.setattr(service, "build_download_command", lambda *_: command.copy())
    foreign = tmp_path / "Talk.mp4"
    handed_off = []
    app.enqueue_transcription_from_download = lambda path, *a, **kw: handed_off.append(Path(path))

    def fetch(*args):
        # A file sync completes between the caption plan and the media plan.
        foreign.write_bytes(b"another recording")
        return [], True, 0

    monkeypatch.setattr(service, "_fetch_subtitles", fetch)
    service._subtitle_phase(task)
    service._media_phase(task)
    for kind, _, result in app.download_events.queue:
        if kind == "done_full":
            service._finish(task, result["status"], result["saved_path"])

    assert foreign.read_bytes() == b"another recording"
    assert [path.read_bytes() for path in handed_off] == [b"video:" + task.url.encode()]


def test_dotted_playlist_captions_move_once(tmp_path):
    from core.download_guard import PlannedItem

    task = VideoDownloadTask("url", str(tmp_path), "Video", {})
    path = tmp_path / "Talk.Part2.en.vtt"
    path.write_bytes(b"captions")
    task.subtitle_files[str(path)] = path.stat()
    plan = [PlannedItem(str(p), str(p)) for p in (tmp_path / "Talk.mp4", tmp_path / "Talk.Part2.mp4")]
    downloads.DownloadService._renumber_subtitles(task, plan, 0, 1)
    assert (tmp_path / "Talk.Part2 (1).en.vtt").read_bytes() == b"captions"


def test_text_replaced_while_other_companions_render_stays_in_place(tmp_path, monkeypatch):
    from core.download_guard import PlannedItem
    from core.integrations import otranscribe

    path = tmp_path / "Talk.en.vtt"
    path.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nSpeech\n", encoding="utf-8")
    text = path.with_suffix(".txt")
    render = otranscribe.whisper_json_to_otr

    def restore(*args, **kwargs):
        assert text.is_file()
        replacement = tmp_path / "corrected.txt"
        replacement.write_bytes(b"restored corrections")
        replacement.replace(text)
        return render(*args, **kwargs)

    service = downloads.DownloadService(SimpleNamespace(download_events=Queue()))
    task = VideoDownloadTask("url", str(tmp_path), "Video", {}, subtitle_lang="en")
    task.subtitle_files[str(path)] = path.stat()
    monkeypatch.setattr(service, "_reserve_name", lambda *_: None)
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *_: ([str(path)], False, 0))
    monkeypatch.setattr(otranscribe, "whisper_json_to_otr", restore)
    service._subtitle_phase(task)
    media = str(tmp_path / "Talk.mp4")
    service._renumber_subtitles(task, [PlannedItem(media, media)], 0, 1)
    assert text.read_bytes() == b"restored corrections"
    assert not (tmp_path / "Talk (1).en.txt").exists()
    assert (tmp_path / "Talk (1).en.otr").is_file()
