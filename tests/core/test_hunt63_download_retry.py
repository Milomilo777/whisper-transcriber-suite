"""A retry must keep the speed cap chosen for the failed download."""
from types import SimpleNamespace

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import build_download_command, build_subtitle_command


def test_retry_keeps_the_media_and_caption_speed_limit(tmp_path):
    task = VideoDownloadTask(
        "https://example.org/talk", str(tmp_path), "Audio",
        {"mode": "Audio", "output": "mp3"}, subtitles_enabled=True,
        subtitle_lang="en", download_rate_limit_kib=256,
    )
    task.status = "error"
    app = SimpleNamespace(
        download_queue=[task], app_config={"download_rate_limit_kib": 1024},
        refresh_download_queue=lambda: None,
        download_service=SimpleNamespace(process_queue=lambda: None),
    )

    App._rerun_download(app, task)

    retry = app.download_queue[-1]
    commands = [
        build_download_command(retry, yt_dlp_path="yt-dlp", bin_path=""),
        build_subtitle_command(retry, "en", yt_dlp_path="yt-dlp", bin_path=""),
    ]
    limits = [cmd[cmd.index("--limit-rate") + 1] if "--limit-rate" in cmd else None for cmd in commands]
    assert limits == ["262144", "262144"]
