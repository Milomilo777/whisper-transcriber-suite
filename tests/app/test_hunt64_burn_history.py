"""A lock clears between the burn thread's failed writes and its UI callback."""
from types import SimpleNamespace
from unittest.mock import Mock

from app.domain.tasks import VideoDownloadTask
from app.services import subbed_video
from app.services.download_service import DownloadService


def test_burn_callback_retries_after_history_returns_false(tmp_path, monkeypatch):
    item = VideoDownloadTask("https://example.invalid/talk", str(tmp_path), "MP4", {},
                             make_subbed_video=True)
    media = tmp_path / "Talk.mp4"
    media.write_bytes(b"video")
    item.saved_path = str(media)
    item.history_id = 1
    stored = [str(media)]
    callbacks = []
    history = Mock()
    app = SimpleNamespace(log=Mock(), history=history, refresh_download_queue=Mock(),
                          post_to_main=callbacks.append)
    app.download_service = DownloadService(app)
    history.finish_download.side_effect = OSError("database is busy")
    monkeypatch.setattr(subbed_video.desktop_alert, "burn_done", Mock())
    monkeypatch.setattr("core.media_audio.probe_audio_tracks", lambda path: [])
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, name: fn())

    def burn(source, subtitles, output, **kwargs):
        with open(output, "wb") as file:
            file.write(b"subtitled")
        return output

    monkeypatch.setattr(subbed_video.burn_subs, "burn", burn)
    subbed_video.start_burn(app, item, str(tmp_path / "Talk.srt"))
    assert history.finish_download.call_count >= 1

    def available(row, *, output_paths, **kwargs):
        stored[:] = output_paths
        return True

    history.finish_download.side_effect = available
    for callback in callbacks:
        callback()
    assert item.status == "finished" and item.burned_path
    assert stored == [str(media), item.burned_path]
